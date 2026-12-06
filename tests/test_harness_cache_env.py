"""Persistent per-repository `{cache_dir}` root (`runtime.cache_root_scope`): one fail-closed, `0700` root outside
every checkout, keyed by the approval key and shared by setup, hooks, read-only probes and later runs, while the
built-in `HOOK_CACHE_ENV` Python caches stay per hook and throwaway."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _git, _harnessed_repo, _make_repo, approval_stub, approve_test_repo

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.harness import approval as ha
from factonio.harness import runtime as hr


def _manifest(repo: Path) -> Path:
    return repo / ".factonio" / "harness.json"


def _load(repo: Path) -> dict[str, Any]:
    return json.loads(_manifest(repo).read_text(encoding="utf-8"))


def _save(repo: Path, data: dict[str, Any]) -> None:
    _manifest(repo).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


_MARKER = "import os; p = os.path.join(os.environ['MY_CACHE_DIR'], 'marker'); "


class TestPersistentCacheRoot(unittest.TestCase):
    """`{cache_dir}` resolves to ONE persistent per-repository root shared by setup, hooks and read-only probes."""

    def _cache_repo(self, home: Path, out: Path) -> Path:
        """A v3 harness whose ``writer`` hook warms ``MY_CACHE_DIR`` (recording its path in ``out``), whose ``reader``
        hook and read-only ``tests`` probe require that warm marker."""
        repo = _harnessed_repo(home)
        data = _load(repo)
        warm = "open(p + '.tmp', 'w').write('warm'); os.replace(p + '.tmp', p); "  # atomic: hooks may run in parallel
        writer = _py(_MARKER + warm + f"open({str(out)!r}, 'w').write(os.environ['MY_CACHE_DIR'])")
        reader = _py(_MARKER + "import sys, time; [time.sleep(0.05) for _ in range(100) if not os.path.exists(p)]; "
                     "sys.exit(0 if open(p).read() == 'warm' else 7)")  # waits for a parallel writer
        data["hooks"] = [{"name": "writer", "kind": "custom", "optional": False, "command": writer},
                         {"name": "reader", "kind": "static_check", "optional": False, "command": reader}]
        data["feature_map"][2].update(read_only=True, commands=[shlex.join(reader)])
        _save(repo, {**data, "cache_env": {"MY_CACHE_DIR": "{cache_dir}/shared"}})
        _commit_all(repo, "cache env hooks")
        approve_test_repo(repo)
        return repo

    def _clean(self, repo: Path) -> None:
        self.assertEqual(_git(repo, "status", "--porcelain", "--ignored"), "")

    def test_cache_root_path_is_keyed_by_the_approval_key_outside_the_checkout(self) -> None:
        root = hr.cache_root_path(Path("/h"), "repo:acme")
        self.assertEqual(root, Path("/h/plugin-data/factonio/caches") / hashlib.sha256(b"repo:acme").hexdigest()[:16])
        self.assertNotEqual(root, hr.cache_root_path(Path("/h"), "path:/src/acme"))

    def test_a_shared_root_is_reused_as_is_and_never_removed(self) -> None:
        with tempfile.TemporaryDirectory() as shared:
            for cache_env in ({"X": "{cache_dir}/x"}, None):
                with hr.cache_root_scope(Path(shared), cache_env, shared=shared) as scope:
                    self.assertEqual(scope, (shared, []))
                self.assertTrue(os.path.isdir(shared))

    def test_hooks_across_runs_and_read_only_probes_share_the_persistent_root(self) -> None:
        from factonio.harness import check_harness, run_harness_hooks, run_read_only_probes

        with isolated_hermes_home() as home:
            out = home / "cache-path"
            repo = self._cache_repo(home, out)
            first = run_harness_hooks(repo, kinds=["custom"])
            second = run_harness_hooks(repo, kinds=["static_check"])  # a later call still sees the warm marker
            probes = run_read_only_probes(repo)
            self.assertEqual((first["ok"], second["ok"], probes["ok"]), (True, True, True), (second, probes))
            self.assertEqual((first["warnings"], second["warnings"], probes["warnings"]), ([], [], []))
            root = hr.cache_root_path(home, ha.resolve_approval_key(repo))
            self.assertEqual(out.read_text(), os.path.realpath(root / "shared"))
            self.assertEqual(stat.S_IMODE(os.lstat(root).st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.lstat(root.parent).st_mode), 0o700)
            chk = check_harness(str(repo), run_hooks=True, run_read_only_probes=True)
            self.assertTrue(chk["ok"], chk["errors"])
            self.assertNotIn(hr.CACHE_ROOT_WARNING, chk["warnings"])
            self._clean(repo)

    def test_an_unusable_root_falls_back_to_one_throwaway_dir_per_check_and_writes_nothing_through_it(self) -> None:
        from factonio.harness import check_harness, run_mechanical_checks

        def symlinked_caches(caches: Path, outside: Path) -> None:
            caches.symlink_to(outside, target_is_directory=True)

        def symlinked_root(caches: Path, outside: Path) -> None:
            caches.mkdir()
            (caches / root_name).symlink_to(outside, target_is_directory=True)

        cases = {
            "symlinked caches": (symlinked_caches, False),
            "symlinked repo root": (symlinked_root, False),
            "caches is a file": (lambda caches, _: caches.write_text("x"), False),
            "foreign owner": (lambda caches, _: (caches / root_name).mkdir(parents=True), True),
        }
        for label, (plant, foreign) in cases.items():
            with self.subTest(label), isolated_hermes_home() as home, tempfile.TemporaryDirectory() as outside:
                out = home / "cache-path"
                repo = self._cache_repo(home, out)
                caches = home / "plugin-data" / "factonio" / "caches"
                caches.parent.mkdir(parents=True, exist_ok=True)
                root_name = hr.cache_root_path(home, ha.resolve_approval_key(repo)).name
                plant(caches, Path(outside))
                uid = os.getuid() + 1 if foreign else os.getuid()
                with mock.patch.object(hr.os, "getuid", return_value=uid):
                    chk = check_harness(str(repo), run_hooks=True, run_read_only_probes=True)
                    first = out.read_text()
                    mech = run_mechanical_checks(str(repo))
                    path, warning = hr.persistent_cache_root(ha.resolve_approval_key(repo))
                shutil.rmtree(path)
                # the read-only probe reads the marker the hooks warmed in the check's ONE throwaway dir
                self.assertTrue(chk["ok"], chk["errors"])
                self.assertEqual((chk["hook_results"]["passed"], chk["read_only_probes_results"]["passed"]), (2, 1))
                self.assertTrue(mech["ok"], mech["errors"])
                self.assertEqual(chk["warnings"].count(hr.CACHE_ROOT_WARNING), 1, chk["warnings"])
                self.assertEqual(warning, hr.CACHE_ROOT_WARNING)
                for used in (first, out.read_text()):
                    self.assertFalse(Path(used).is_relative_to(caches))
                    self.assertFalse(os.path.lexists(used), "the throwaway cache dir must be removed")
                self.assertEqual(os.listdir(outside), [])
                if foreign:
                    self.assertEqual(os.listdir(caches / root_name), [])
                self._clean(repo)

    def test_setup_steps_resolve_cache_env_under_the_same_root(self) -> None:
        with isolated_hermes_home() as home, hr.open_runner_session(home) as host:
            out = home / "setup-cache"
            write = _py(f"import os; open({str(out)!r}, 'w').write(os.environ['MY_CACHE_DIR'])")
            res = hr.run_setup_steps(home, [{"cwd": ".", "argv": write}], 30,
                                     cache_env={"MY_CACHE_DIR": "{cache_dir}/s"}, runner_session=host,
                                     approval_key="repo:acme")
            self.assertEqual((res["ok"], res["warnings"]), (True, []))
            self.assertEqual(out.read_text(), os.path.realpath(hr.cache_root_path(home, "repo:acme") / "s"))

    def test_setup_fails_closed_without_running_when_a_cache_entry_escapes_the_root(self) -> None:
        with isolated_hermes_home() as home, hr.open_runner_session(home) as host, \
                tempfile.TemporaryDirectory() as outside:
            out = home / "setup-ran"
            root = Path(hr.persistent_cache_root("repo:acme")[0])
            (root / "s").symlink_to(outside, target_is_directory=True)
            res = hr.run_setup_steps(home, [{"cwd": ".", "argv": _py(f"open({str(out)!r}, 'w')")}], 30,
                                     cache_env={"MY_CACHE_DIR": "{cache_dir}/s"}, runner_session=host,
                                     approval_key="repo:acme")
            self.assertEqual((res["ok"], res["status"], res["label"]), (False, "fail", "setup_steps"))
            self.assertIn("cache_env MY_CACHE_DIR resolves outside", res["error"])
            self.assertFalse(out.exists())
            self.assertEqual(os.listdir(outside), [])

    def test_mechanical_verify_keys_setup_hooks_and_probes_by_the_registered_checkout(self) -> None:
        from factonio.harness import run_mechanical_verify_local

        for unusable in (False, True):
            with self.subTest(unusable=unusable), isolated_hermes_home() as home, \
                    tempfile.TemporaryDirectory() as outside:
                out, setup_out = home / "cache-path", home / "setup-cache"
                repo = self._cache_repo(home, out)
                data = _load(repo)
                data["setup_steps"] = [{"cwd": ".", "argv": _py(  # setup warms the cache for the (parallel) hooks
                    _MARKER + "open(p, 'w').write('warm'); "
                    f"open({str(setup_out)!r}, 'w').write(os.environ['MY_CACHE_DIR'])")}]
                _save(repo, data)
                head = _commit_all(repo, "cache env setup")
                approve_test_repo(repo)
                caches = home / "plugin-data" / "factonio" / "caches"
                if unusable:  # setup, hooks and probes still share the run's ONE throwaway root
                    caches.parent.mkdir(parents=True, exist_ok=True)
                    caches.symlink_to(outside, target_is_directory=True)
                res = run_mechanical_verify_local(str(repo), head_sha=head, base_ref=head)
                self.assertEqual(res["mechanical_checks"]["status"], "pass", res["public_errors"])
                self.assertEqual(setup_out.read_text(), out.read_text())
                if unusable:
                    self.assertFalse(Path(out.read_text()).is_relative_to(caches))
                    self.assertFalse(os.path.lexists(out.read_text()), "the throwaway cache dir must be removed")
                    self.assertEqual(os.listdir(outside), [])
                else:  # never the clone's own key
                    want = os.path.realpath(hr.cache_root_path(home, ha.resolve_approval_key(repo)) / "shared")
                    self.assertEqual(out.read_text(), want)
                self._clean(repo)


class TestCacheEnvRuns(unittest.TestCase):
    """Read-only probes get the shared ``cache_env``; the built-in Python caches stay per hook and throwaway."""

    ENV_PROBE = (f"{shlex.quote(sys.executable)} -c \"import os; "
                 "print(os.environ.get('MY_CACHE_DIR'), os.environ['PYTHONDONTWRITEBYTECODE'])\"")

    def test_read_only_probes_resolve_cache_env_under_the_persistent_root(self):
        from factonio.harness import run_read_only_probes
        from factonio.harness.approval import resolve_approval_key
        from factonio.harness.runtime import cache_root_path

        fmap = [{"id": "q", "read_only": True, "commands": [self.ENV_PROBE]}]
        with isolated_hermes_home() as home, approval_stub():
            repo = _make_repo(home)
            res = run_read_only_probes(repo, feature_map=fmap, cache_env={"MY_CACHE_DIR": "{cache_dir}/q"})
            keyed = run_read_only_probes(repo, feature_map=fmap, cache_env={"MY_CACHE_DIR": "{cache_dir}/q"},
                                         approval_key="repo:acme")
            plain = run_read_only_probes(repo, feature_map=fmap)  # no harness.json: no effective cache_env
            self.assertEqual(_git(repo, "status", "--porcelain", "--ignored"), "")
        for probe, key in ((res, resolve_approval_key(str(repo))), (keyed, "repo:acme")):
            self.assertTrue(probe["ok"], probe)
            want = os.path.realpath(cache_root_path(home, key) / "q")
            self.assertEqual([r["stdout"] for r in probe["results"][0]["runs"]], [f"{want} 1\n"] * 2)
        self.assertTrue(plain["ok"], plain)
        self.assertEqual(plain["results"][0]["runs"][0]["stdout"], "None 1\n")

    def test_hooks_without_cache_env_keep_per_hook_throwaway_python_caches_and_no_persistent_root(self):
        """Schema v2 (and explicit hooks) have no `cache_env`: only the per-hook `HOOK_CACHE_ENV` dirs exist."""
        from factonio.harness import run_harness_hooks

        probe = 'printf "%s|%s|%s" "$PYTHONPYCACHEPREFIX" "$MYPY_CACHE_DIR" "$RUFF_CACHE_DIR"'
        hooks = [{"name": f"probe-{i}", "kind": "custom", "command": probe} for i in range(2)]
        with isolated_hermes_home() as home, approval_stub():
            repo = _make_repo(home)
            res = run_harness_hooks(repo, hooks=hooks)
            self.assertTrue(res["ok"], res["results"])
            self.assertEqual(res["warnings"], [])
            dirs = [r["stdout"].split("|") for r in res["results"]]
            parents = {str(Path(d).parent) for d in dirs[0] + dirs[1]}
            self.assertEqual(len(parents), 2, parents)  # one cache dir per hook
            self.assertFalse(any(os.path.lexists(p) for p in parents), "per-hook caches must be removed")
            self.assertFalse((home / "plugin-data" / "factonio" / "caches").exists())


class TestParallelUnsafeCacheEnv(unittest.TestCase):
    """Concurrent hooks get their own persistent `PARALLEL_UNSAFE_CACHE_ENV_KEYS` cache; every other key stays shared."""

    PROBE = 'printf "%s|%s" "$NPM_CONFIG_CACHE" "$GOCACHE"'
    CACHE_ENV = {"NPM_CONFIG_CACHE": "{cache_dir}/npm", "GOCACHE": "{cache_dir}/go"}

    def _run(self, repo: Path, parallel: bool) -> list[list[str]]:
        from factonio.harness import run_harness_hooks

        hooks = [{"name": f"formal-{i}", "kind": "custom", "command": self.PROBE} for i in range(3)]
        with mock.patch.dict(os.environ, {hr.PARALLEL_HOOKS_ENV: ""}):
            res = run_harness_hooks(repo, hooks=hooks, cache_env=self.CACHE_ENV, parallel_hooks=parallel,
                                    approval_key="repo:acme")
        self.assertTrue(res["ok"], res["results"])
        return [r["stdout"].split("|") for r in res["results"]]

    def test_parallel_hooks_isolate_npm_cache_per_hook_and_share_every_other_key(self) -> None:
        with isolated_hermes_home() as home, approval_stub():
            repo = _make_repo(home)
            first, second = self._run(repo, True), self._run(repo, True)
            serial = self._run(repo, False)
            root = os.path.realpath(hr.cache_root_path(home, "repo:acme"))
            self.assertTrue(all(os.path.isdir(r[0]) for r in first + serial))
        npm = [r[0] for r in first]
        self.assertEqual(len(set(npm)), 3, npm)  # zero collision between concurrent hooks
        self.assertEqual(npm, [r[0] for r in second])  # persistent: the same hook reuses its dir across runs
        for i, path in enumerate(npm):
            digest = hashlib.sha256(f"formal-{i}".encode()).hexdigest()[:12]
            self.assertEqual(path, os.path.join(root, "npm", f"hook-{digest}"))
        self.assertEqual({r[1] for r in first + second + serial}, {os.path.join(root, "go")})
        self.assertEqual({r[0] for r in serial}, {os.path.join(root, "npm")})  # serial hooks share npm

    def test_rewritten_templates_stay_inside_the_container_cache_dir_and_fail_closed(self) -> None:
        isolated = hr.parallel_hook_cache_env({**self.CACHE_ENV, "WHOLE": "{cache_dir}"}, "h")
        self.assertIsNotNone(isolated)
        resolved = hr.resolve_container_cache_env(isolated, "/tmp/factonio-cache-abc")
        digest = hashlib.sha256(b"h").hexdigest()[:12]
        self.assertEqual(resolved, {"NPM_CONFIG_CACHE": f"/tmp/factonio-cache-abc/npm/hook-{digest}",
                                    "GOCACHE": "/tmp/factonio-cache-abc/go", "WHOLE": "/tmp/factonio-cache-abc"})
        self.assertIsNone(hr.parallel_hook_cache_env({}, "h"))
        with self.assertRaises(ValueError):  # a rewritten template over the path-length limit is rejected
            hr.parallel_hook_cache_env({"NPM_CONFIG_CACHE": "{cache_dir}/" + "n" * 128 + "/" + "m" * 127}, "h")
