"""Lockfile-keyed copy-on-write ``dep_cache`` snapshots (`harness.dep_snapshot` shell over the pure `dep_policy`):
a matched setup step is served from a sealed snapshot (hit) or runs and is sealed (miss); every unsafe or
unsupported case falls back to running the step with a fixed receipt reason, and no byte copy ever counts.

Real-CoW cases run on a reflink filesystem (btrfs / XFS / APFS): they skip with a reason elsewhere unless
``FACTONIO_REQUIRE_COW_TESTS=1`` turns the skip into a failure; ``FACTONIO_COW_TEST_DIR`` picks the directory
(default `tempfile.gettempdir()`). Every other case swaps the clone primitive for a test-only fake.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _harnessed_repo, approve_test_repo, harness_cli

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.harness import dep_snapshot as ds
from factonio.harness import runtime as hr
from factonio.harness.schema import normalize_setup_receipt

# The installer every case runs: it logs each real run outside the checkout, fills node_modules from deps.lock and
# links a relative `.bin` shim; ``extra`` (a Python snippet) lets a case add an unsafe entry or a side effect.
INSTALL = """import os, sys
open(sys.argv[1], "a").write("ran\\n")
lock = open("deps.lock").read()
os.makedirs("node_modules/pkg/lib", exist_ok=True)
open("node_modules/pkg/index.js", "w").write(lock)
open("node_modules/pkg/lib/big.bin", "wb").write(b"x" * 8192)
os.makedirs("node_modules/.bin", exist_ok=True)
os.symlink("../pkg/index.js", "node_modules/.bin/tool")
exec(open("extra.py").read())
"""


# A fake `go` (put first on PATH) for the `go` Stack Pack default tree: `go env GOVERSION` prints one version line,
# `go mod vendor` logs each real run to LOG and fills the gitignored vendor/ from go.mod / go.sum like Go does.
FAKE_GO = """import os, sys
if sys.argv[1:] == ["env", "GOVERSION"]:
    print("go1.26.0")
    raise SystemExit(0)
assert sys.argv[1:] == ["mod", "vendor"], sys.argv
open(LOG, "a").write("ran\\n")
os.makedirs("vendor/golang.org/x/text/language", exist_ok=True)
open("vendor/modules.txt", "w").write("# golang.org/x/text v0.14.0\\n## explicit; go 1.22\\ngolang.org/x/text/language\\n")
open("vendor/golang.org/x/text/language/tags.go", "w").write(open("go.sum").read())
exec(open("extra.py").read())
"""
GO_TREE = {"installer": ["go", "mod", "vendor"], "dir": "vendor", "lockfiles": ["go.sum", "go.mod"]}

ROOT_BYPASSES_MODES = hasattr(os, "geteuid") and os.geteuid() == 0


def _fake_ficlone(src_fd: int, dst_fd: int) -> None:
    """Test-only stand-in for FICLONE on filesystems without reflinks (a byte copy the module itself never does)."""
    os.lseek(src_fd, 0, os.SEEK_SET)
    while chunk := os.read(src_fd, 1 << 16):
        os.write(dst_fd, chunk)


def cow_supported(directory: str) -> bool:
    """Whether the platform's production clone primitive (`dep_snapshot.probe_store_cow`: Linux ``FICLONE``, macOS
    ``clonefile``) works in ``directory``."""
    try:
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            ds.probe_store_cow(Path(tmp), Path(tmp) / "clone")
        return True
    except (OSError, ds.DepCacheError):
        return False


def clone_primitive() -> str:
    """The name of the `dep_snapshot` clone function this platform dispatches to (what a fault injection patches)."""
    return "clonefile" if ds._cow_platform() == "darwin" else "_ficlone"


class DepRepo:
    """A committed, owner-approved v3 harness whose one setup step is the `INSTALL` installer of ``node_modules``."""

    tree = "node_modules"

    def __init__(self, home: Path, dep_cache: Any = None, extra: str = "", **manifest: Any) -> None:
        self.home, self.repo = home, _harnessed_repo(home)
        self.log = home / "install.log"
        (self.repo / "install.py").write_text(INSTALL, encoding="utf-8")
        (self.repo / "extra.py").write_text(extra, encoding="utf-8")
        (self.repo / "deps.lock").write_text("v1", encoding="utf-8")
        (self.repo / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
        self.argv = [sys.executable, "install.py", str(self.log)]
        tree = {"installer": self.argv[:2], "dir": "node_modules", "lockfiles": ["deps.lock"]}
        self.write({"setup_steps": [{"cwd": ".", "argv": self.argv}], "regenerable_dirs": ["node_modules"],
                    "dep_cache": {"trees": [tree]} if dep_cache is None else dep_cache, **manifest})

    def write(self, fields: dict[str, Any]) -> None:
        path = self.repo / ".factonio" / "harness.json"
        self.manifest = {**json.loads(path.read_text(encoding="utf-8")), **fields}
        path.write_text(json.dumps(self.manifest, indent=2) + "\n", encoding="utf-8")
        _commit_all(self.repo, "dep cache")
        approve_test_repo(self.repo)

    def setup(self) -> dict[str, Any]:
        steps = hr.normalize_setup_steps(self.manifest)
        return hr.run_setup_steps(self.repo, steps, 120, cache_env=hr.effective_stack_metadata(self.manifest)["cache_env"])

    def runs(self) -> int:
        return self.log.read_text().count("ran") if self.log.exists() else 0

    def reset(self) -> None:
        hr.facade()._remove_temp_dir(self.repo / self.tree)  # read-only payload dirs too

    @property
    def store(self) -> Path:
        return hr.cache_root_path(self.home, hr.resolve_approval_key(self.repo)) / "deps"

    def entries(self) -> list[str]:
        return sorted(n for n in os.listdir(self.store) if len(n) == 64) if self.store.exists() else []

    def leftovers(self) -> list[str]:
        return [n for n in os.listdir(self.repo) if ".factonio-" in n]


def receipt(res: dict[str, Any]) -> tuple[Any, ...]:
    rec = normalize_setup_receipt(res)["dep_cache"]
    return rec["status"], rec["reason"], rec["hydrated"], rec["sealed"]


@contextlib.contextmanager
def fake_cow() -> Iterator[None]:
    with mock.patch.object(ds, "_ficlone", _fake_ficlone), mock.patch.object(ds, "_cow_platform", return_value="linux"):
        yield


class GoVendorRepo(DepRepo):
    """A committed, owner-approved schema-v4 Go module whose one setup step is ``go mod vendor`` (`FAKE_GO`) and
    whose manifest declares no ``regenerable_dirs``: only the ``go`` Stack Pack prunes the gitignored ``vendor/``."""

    tree = "vendor"

    def __init__(self, home: Path, dep_cache: Any = None, extra: str = "", stack: tuple[str, ...] = ("go",),
                 steps: tuple[tuple[str, ...], ...] = (("go", "mod", "vendor"),)) -> None:
        self.home, self.repo = home, _harnessed_repo(home)
        self.log = home / "install.log"
        bin_dir = home / "bin"
        bin_dir.mkdir()
        for name, body in (("go", FAKE_GO.replace("LOG", repr(str(self.log)))), ("composer", "")):
            (bin_dir / name).write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
            (bin_dir / name).chmod(0o755)
        self.path = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
        files = {"go.mod": "module example.com/fx\n\ngo 1.22\n\nrequire golang.org/x/text v0.14.0\n",
                 "go.sum": "golang.org/x/text v0.14.0 h1:abc=\n", "extra.py": extra, ".gitignore": "vendor/\n"}
        for name, text in files.items():
            (self.repo / name).write_text(text, encoding="utf-8")
        path = self.repo / ".factonio" / "harness.json"
        # The detected python toolkit no longer matches the replaced stack.
        drop = {"regenerable_dirs", "toolkit"}
        base = {k: x for k, x in json.loads(path.read_text(encoding="utf-8")).items() if k not in drop}
        path.write_text(json.dumps(base), encoding="utf-8")
        self.argv = list(steps[0])
        self.write({"stack": list(stack), "setup_steps": [{"cwd": ".", "argv": list(s)} for s in steps],
                    "dep_cache": {} if dep_cache is None else dep_cache})

    def setup(self) -> dict[str, Any]:
        with mock.patch.dict(os.environ, {"PATH": self.path}):
            return super().setup()


class SealGuardScenarios:
    """Miss / hit scenarios shared by the real-reflink class and the portable `fake_cow` class (which always runs,
    e.g. on a CI ``ext4`` runner): ``cow()`` is the clone context of a case."""

    cow: Any

    def _seals_nothing_and_keeps_outputs(self: Any, arrange: Any, extra: str, check: Any) -> None:
        """A step whose ``extra`` side effect (after ``arrange``) lands outside the tree is never sealed, so a
        repeat run still produces it."""
        with isolated_hermes_home() as home, self.cow():
            dep = DepRepo(home, extra=extra)
            arrange(dep)
            for run in (1, 2):
                res = dep.setup()
                self.assertTrue(res["ok"], res)
                self.assertEqual((receipt(res), dep.runs()), (("miss_not_cacheable", "step_side_effects", 0, 0), run))
                self.assertTrue(check(dep), run)
                self.assertEqual(dep.entries(), [])
                dep.reset()

    def test_a_write_inside_an_existing_ignored_directory_refuses_the_seal(self: Any) -> None:
        def arrange(dep: DepRepo) -> None:
            (dep.repo / ".gitignore").write_text("node_modules/\nbuild/\n", encoding="utf-8")
            _commit_all(dep.repo, "ignore build")
            (dep.repo / "build").mkdir()
            (dep.repo / "build" / "keep").write_text("k", encoding="utf-8")

        self._seals_nothing_and_keeps_outputs(
            arrange, "os.makedirs('build/gen', exist_ok=True); open('build/gen/out.txt', 'w').write('x')",
            lambda dep: (dep.repo / "build/gen/out.txt").is_file())

    def test_a_content_edit_of_an_existing_outside_file_refuses_the_seal(self: Any) -> None:
        def arrange(dep: DepRepo) -> None:
            (dep.repo / "generated.txt").write_text("old", encoding="utf-8")

        def check(dep: DepRepo) -> bool:
            done = (dep.repo / "generated.txt").read_text(encoding="utf-8") == "new"
            (dep.repo / "generated.txt").write_text("old", encoding="utf-8")  # an earlier step's output again
            return done

        self._seals_nothing_and_keeps_outputs(arrange, "open('generated.txt', 'w').write('new')", check)

    def test_an_empty_directory_made_outside_the_tree_refuses_the_seal(self: Any) -> None:
        def check(dep: DepRepo) -> bool:  # git status never lists an empty directory
            made = (dep.repo / "generated/out").is_dir()
            shutil.rmtree(dep.repo / "generated")
            return made

        self._seals_nothing_and_keeps_outputs(lambda dep: None, "os.makedirs('generated/out')", check)

    def test_a_planted_git_tag_is_never_sealed(self: Any) -> None:
        with isolated_hermes_home() as home, self.cow():
            dep = DepRepo(home, extra="import subprocess; subprocess.run(['git', 'tag', 'planted'], check=True)")
            res = dep.setup()
            self.assertIn("refs/tags/planted", str(res["error"]))  # the setup mutation guard rejects the run
            self.assertEqual((dep.runs(), dep.entries()), (1, []))  # and no later clean clone skips the step

    def test_an_edited_cache_env_template_is_a_new_key(self: Any) -> None:
        extra = "open('node_modules/pkg/cache.txt', 'w').write(os.path.basename(os.environ['MY_CACHE_DIR']))"
        with isolated_hermes_home() as home, self.cow():
            dep = DepRepo(home, extra=extra, cache_env={"MY_CACHE_DIR": "{cache_dir}/first"})
            self.assertEqual(receipt(dep.setup()), ("miss_sealed", None, 0, 1))
            dep.reset()
            self.assertEqual(receipt(dep.setup()), ("hit", None, 1, 0))  # the same template still hits
            dep.reset()
            dep.write({"cache_env": {"MY_CACHE_DIR": "{cache_dir}/second"}})  # changed and re-approved
            res = dep.setup()
            self.assertEqual((receipt(res), dep.runs()), (("miss_sealed", None, 0, 1), 2))
            self.assertEqual((dep.repo / "node_modules/pkg/cache.txt").read_text(), "second")
            self.assertEqual(len(dep.entries()), 2)

    def test_a_hit_of_read_only_payload_entries_is_owner_writable(self: Any) -> None:
        extra = ("os.chmod('node_modules/pkg/index.js', 0o444); os.makedirs('node_modules/ro/sub');"
                 "open('node_modules/ro/sub/f', 'w').write('f'); os.chmod('node_modules/ro/sub/f', 0o444);"
                 "os.chmod('node_modules/ro/sub', 0o555); os.chmod('node_modules/ro', 0o555)")
        with isolated_hermes_home() as home, self.cow():
            dep = DepRepo(home, extra=extra)
            self.assertEqual(receipt(dep.setup()), ("miss_sealed", None, 0, 1))
            dep.reset()
            self.assertEqual((receipt(dep.setup()), dep.runs()), (("hit", None, 1, 0), 1))
            tree = dep.repo / "node_modules"
            for rel, mode in (("pkg/index.js", 0o644), ("ro", 0o755), ("ro/sub", 0o755), ("ro/sub/f", 0o644)):
                self.assertEqual(stat.S_IMODE(os.lstat(tree / rel).st_mode), mode, rel)
            (tree / "pkg/index.js").write_text("edited")
            (tree / "ro/sub/f").write_text("edited")
            (tree / "ro/sub/new").write_text("new")
            self.assertEqual(dep.leftovers(), [])


class TestRealCopyOnWrite(SealGuardScenarios, unittest.TestCase):
    """Real reflinks on this host (btrfs / XFS): miss seals, hit hydrates real, owner-writable, unshared inodes."""

    cow = staticmethod(contextlib.nullcontext)

    def setUp(self) -> None:
        directory = os.environ.get("FACTONIO_COW_TEST_DIR") or tempfile.gettempdir()
        if not cow_supported(directory):
            if os.environ.get("FACTONIO_REQUIRE_COW_TESTS") == "1":
                self.fail(f"FACTONIO_REQUIRE_COW_TESTS=1 but {directory} has no copy-on-write clones")
            self.skipTest(f"no copy-on-write clones in {directory} (set FACTONIO_COW_TEST_DIR on btrfs / XFS)")
        patcher = mock.patch.object(tempfile, "tempdir", directory)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_miss_seals_a_verified_snapshot_and_a_hit_materializes_it_without_running_the_step(self) -> None:
        with isolated_hermes_home() as home:
            dep = DepRepo(home)
            self.assertEqual(receipt(dep.setup()), ("miss_sealed", None, 0, 1))
            (key,) = dep.entries()
            entry = dep.store / key
            self.assertEqual(stat.S_IMODE(os.lstat(entry).st_mode), 0o500)
            self.assertEqual(stat.S_IMODE(os.lstat(entry / "meta.json").st_mode), 0o400)
            self.assertEqual(stat.S_IMODE(os.lstat(dep.store).st_mode), 0o700)
            meta = json.loads((entry / "meta.json").read_text())
            self.assertEqual({k: meta[k] for k in ("key", "tree", "file_count", "dir_count", "symlink_count")},
                             {"key": key, "tree": "node_modules", "file_count": 2, "dir_count": 3, "symlink_count": 1})
            self.assertNotIn(str(dep.repo), json.dumps(meta))
            dep.reset()
            res = dep.setup()
            self.assertTrue(res["ok"], res)
            self.assertEqual((receipt(res), dep.runs()), (("hit", None, 1, 0), 1))
            index = dep.repo / "node_modules/pkg/index.js"
            self.assertEqual(index.read_text(), "v1")
            self.assertEqual(os.readlink(dep.repo / "node_modules/.bin/tool"), "../pkg/index.js")
            self.assertFalse((dep.repo / "node_modules").is_symlink())
            self.assertNotEqual(os.lstat(index).st_ino, os.lstat(entry / "tree/pkg/index.js").st_ino)
            index.write_text("edited")  # owner-writable, and the sealed snapshot is untouched
            self.assertEqual((entry / "tree/pkg/index.js").read_text(), "v1")
            self.assertEqual(dep.leftovers(), [])

    def test_a_changed_lockfile_is_a_new_key(self) -> None:
        with isolated_hermes_home() as home:
            dep = DepRepo(home)
            dep.setup()
            dep.reset()
            (dep.repo / "deps.lock").write_text("v2")
            _commit_all(dep.repo, "bump")
            self.assertEqual(receipt(dep.setup()), ("miss_sealed", None, 0, 1))
            self.assertEqual((len(dep.entries()), dep.runs()), (2, 2))

    def test_a_clone_failure_at_hydration_falls_back_and_leaves_no_partial_tree(self) -> None:
        with isolated_hermes_home() as home:
            dep = DepRepo(home)
            dep.setup()
            dep.reset()
            name = clone_primitive()
            real = getattr(ds, name)
            calls: list[int] = []

            def flaky(*args: Any) -> Any:
                calls.append(1)
                if len(calls) > 1:  # the pre-probe passes, the hydration clone fails
                    raise OSError(errno.EXDEV, "cross-device")
                return real(*args)

            with mock.patch.object(ds, name, flaky):
                res = dep.setup()
            self.assertEqual((receipt(res), dep.runs()), (("fallback", "cross_device", 0, 0), 2))
            self.assertEqual(dep.leftovers(), [])
            self.assertEqual(len(dep.entries()), 1)


class TestPortableSealGuard(SealGuardScenarios, unittest.TestCase):
    """The `SealGuardScenarios` through the test-only `fake_cow` clone: always run, whatever the filesystem."""

    cow = staticmethod(fake_cow)


class TestFailClosedBypass(unittest.TestCase):
    def test_unsupported_clones_bypass_and_the_step_runs(self) -> None:
        cases = ((errno.EXDEV, "cross_device"), (errno.EOPNOTSUPP, "cow_unsupported"), (errno.ENOSYS, "cow_unsupported"),
                 (errno.ENOTTY, "cow_unsupported"), (errno.EINVAL, "cow_unsupported"), (errno.EIO, "cow_failed"))
        for code, reason in cases:
            with self.subTest(code=code), isolated_hermes_home() as home:
                dep = DepRepo(home)
                with mock.patch.object(ds, "_ficlone", side_effect=OSError(code, os.strerror(code))), \
                        mock.patch.object(ds, "_cow_platform", return_value="linux"):
                    res = dep.setup()
                self.assertTrue(res["ok"], res)
                self.assertEqual((receipt(res), dep.runs()), (("bypassed", reason, 0, 0), 1))
                self.assertEqual((dep.entries(), dep.leftovers()), ([], []))

    def test_no_copy_on_write_platform_bypasses(self) -> None:
        for name, want in (("linux", "linux"), ("darwin", "darwin"), ("freebsd14", None), ("win32", None)):
            with self.subTest(platform=name), mock.patch.object(ds.sys, "platform", name):
                if want is None:
                    with self.assertRaises(ds.DepCacheError) as ctx:
                        ds._cow_platform()
                    self.assertEqual(ctx.exception.reason, "cow_unsupported")
                else:
                    self.assertEqual(ds._cow_platform(), want)
        with isolated_hermes_home() as home:
            dep = DepRepo(home)
            with mock.patch.object(ds, "_cow_platform", side_effect=ds.DepCacheError("cow_unsupported")):
                self.assertEqual(receipt(dep.setup()), ("bypassed", "cow_unsupported", 0, 0))

    def test_devcontainer_runtime_always_bypasses(self) -> None:
        req = mock.Mock(dep_cache={}, pack_trees=[{"installer": ["npm", "ci"], "dir": "node_modules",
                                                   "lockfiles": ["package-lock.json"], "probes": []}],
                        steps=[{"cwd": ".", "argv": ["npm", "ci"]}], regenerable_dirs=["node_modules"], container=True)
        ran: list[int] = []
        failed, rec = ds.setup_with_dep_cache(req, lambda i: (ran.append(i) or {"ok": True}, None))
        self.assertEqual((failed, ran, rec["status"], rec["reason"], rec["trees"]),
                         (None, [0], "bypassed", "container_runtime", 1))

    def test_precondition_bypasses(self) -> None:
        cases = {
            "target_exists": lambda dep: (dep.repo / "node_modules").mkdir(),
            "lockfile_missing": lambda dep: (dep.repo / "deps.lock").rename(dep.repo / "Deps.lock"),
        }
        for reason, arrange in cases.items():
            with self.subTest(reason=reason), isolated_hermes_home() as home, fake_cow():
                dep = DepRepo(home)
                arrange(dep)
                res = dep.setup()
                self.assertEqual((receipt(res)[:2], dep.runs()), (("bypassed", reason), 1))

    def test_a_tree_tracked_at_head_is_never_hydrated(self) -> None:
        with isolated_hermes_home() as home, fake_cow():
            dep = DepRepo(home)
            (dep.repo / ".gitignore").write_text("")
            (dep.repo / "node_modules").mkdir()
            (dep.repo / "node_modules" / "keep").write_text("tracked")
            _commit_all(dep.repo, "vendored")
            shutil.rmtree(dep.repo / "node_modules")
            self.assertEqual(receipt(dep.setup())[:2], ("bypassed", "tracked_tree"))

    def test_probe_output_is_part_of_the_key_and_a_bad_probe_bypasses(self) -> None:
        def tree(code: str) -> dict[str, Any]:
            return {"trees": [{"installer": [sys.executable, "install.py"], "dir": "node_modules",
                               "lockfiles": ["deps.lock"], "probes": [[sys.executable, "-c", code]]}]}

        with isolated_hermes_home() as home, fake_cow():
            version = "print(open('version.txt').read())"  # one fixed argv: only its stdout changes
            dep = DepRepo(home, tree(version))
            for text, want in (("node 20", "miss_sealed"), ("node 22", "miss_sealed"), ("node 20", "hit")):
                with self.subTest(version=text):
                    (dep.repo / "version.txt").write_text(text, encoding="utf-8")
                    self.assertEqual(receipt(dep.setup())[0], want)
                    dep.reset()
            self.assertEqual((len(dep.entries()), dep.runs()), (2, 2))
            for code in ("import sys; sys.exit(3)", "print('x' * 200)", "print('\\x07bell')"):
                with self.subTest(code=code):
                    dep.write({"dep_cache": tree(code)})
                    self.assertEqual(receipt(dep.setup())[:2], ("bypassed", "probe_failed"))
                    dep.reset()

    def test_a_fifo_lockfile_bypasses_without_blocking(self) -> None:
        tree = {"installer": [sys.executable, "install.py"], "dir": "node_modules", "lockfiles": ["deps.lock", "x.lock"]}
        with isolated_hermes_home() as home, fake_cow():
            dep = DepRepo(home, {"trees": [tree]})
            os.mkfifo(dep.repo / "x.lock")
            done: list[dict[str, Any]] = []
            worker = threading.Thread(target=lambda: done.append(dep.setup()), daemon=True)
            worker.start()
            worker.join(60)
            self.assertFalse(worker.is_alive(), "opening a FIFO lockfile blocked setup")
            self.assertEqual((receipt(done[0])[:2], dep.runs()), (("bypassed", "lockfile_missing"), 1))

    def test_a_spent_budget_never_runs_a_probe_or_publishes_a_hit(self) -> None:
        req = mock.Mock(budget=(0.0, 0))
        with self.assertRaises(ds.DepCacheError) as ctx:
            ds.DepCacheRun(req, [], Path("/nonexistent"), {}).probe_timeout()
        self.assertEqual(ctx.exception.reason, "probe_failed")
        with isolated_hermes_home() as home, fake_cow():
            dep = DepRepo(home)
            dep.setup()
            dep.reset()
            cloned: list[int] = []
            real = ds.DepCacheRun.clone_entry

            def clone_then_spend(run: Any, *args: Any) -> Any:
                cloned.append(1)
                return real(run, *args)

            with mock.patch.object(ds.DepCacheRun, "clone_entry", clone_then_spend), \
                    mock.patch.object(ds.DepCacheRun, "remaining", lambda run: 0 if cloned else 60):
                res = dep.setup()
            self.assertEqual((receipt(res)[:2], dep.runs(), dep.leftovers()), (("fallback", "cow_failed"), 2, []))

    def test_an_installer_matching_two_steps_is_ambiguous(self) -> None:
        with isolated_hermes_home() as home:
            dep = DepRepo(home, extra="import shutil; shutil.rmtree('node_modules')")
            dep.write({"setup_steps": [{"cwd": ".", "argv": dep.argv}, {"cwd": ".", "argv": [*dep.argv, "again"]}]})
            res = dep.setup()
            self.assertTrue(res["ok"], res)
            self.assertEqual((receipt(res), dep.runs()), (("bypassed", "ambiguous_step", 0, 0), 2))

    def test_an_unusable_store_bypasses(self) -> None:
        with isolated_hermes_home() as home, fake_cow():
            dep = DepRepo(home)
            ds.store_dir(dep.store)
            dep.store.chmod(0o755)
            self.assertEqual(receipt(dep.setup())[:2], ("bypassed", "store_unusable"))
            dep.store.chmod(0o700)
            dep.store.rmdir()
            dep.store.symlink_to(home)
            dep.reset()
            self.assertEqual(receipt(dep.setup())[:2], ("bypassed", "store_unusable"))
            self.assertEqual(dep.runs(), 2)

    def test_a_throwaway_cache_root_bypasses_instead_of_using_the_persistent_store(self) -> None:
        # a privileged runner ignores mode bits, so only the symlink case is meaningful there
        spoils = ("symlinked_cache_entry",) + (() if ROOT_BYPASSES_MODES else ("read_only_cache_dir",))
        for spoil in spoils:
            with self.subTest(spoil=spoil), isolated_hermes_home() as home, fake_cow():
                dep = DepRepo(home, cache_env={"MY_CACHE_DIR": "{cache_dir}/m"})
                self.assertEqual(receipt(dep.setup())[0], "miss_sealed")
                dep.reset()
                cache_dir = dep.store.parent
                if spoil == "symlinked_cache_entry":
                    (cache_dir / "m").rmdir()
                    os.symlink(home, cache_dir / "m")
                else:
                    cache_dir.chmod(0o500)
                try:
                    res = dep.setup()
                finally:
                    cache_dir.chmod(0o700)
                self.assertEqual(res["warnings"], [hr.CACHE_ROOT_WARNING])
                self.assertEqual((receipt(res)[:2], dep.runs()), (("bypassed", "store_unusable"), 2))

    def test_the_store_chain_is_validated_from_the_plugin_data_root(self) -> None:
        def layout(tmp: str) -> tuple[Path, Path]:
            plugin = Path(tmp, "plugin-data", "factonio")
            return plugin, plugin / "caches" / "0123456789abcdef" / "deps"

        def unusable(spoil: Any) -> bool:
            with tempfile.TemporaryDirectory() as tmp:
                plugin, deps = layout(tmp)
                ds.store_dir(deps)
                spoil(plugin, deps)
                try:
                    ds.store_dir(deps)
                except ds.DepCacheError as exc:
                    return exc.reason == "store_unusable"
                finally:
                    for part in (plugin, deps.parent.parent, deps.parent):
                        if part.is_dir() and not part.is_symlink():
                            part.chmod(0o700)
                return False

        def symlinked_plugin(plugin: Path, deps: Path) -> None:
            real = plugin.with_name("real")
            plugin.rename(real)
            plugin.symlink_to(real)

        with tempfile.TemporaryDirectory() as tmp:
            plugin, deps = layout(tmp)
            self.assertEqual(ds.store_dir(deps), deps)
            self.assertEqual([stat.S_IMODE(os.lstat(p).st_mode) for p in (deps.parent.parent, deps.parent, deps)],
                             [0o700] * 3)
        spoils = {"symlinked <P>": symlinked_plugin, "world-writable <P>": lambda p, d: p.chmod(0o777),
                  "group-readable caches/": lambda p, d: d.parent.parent.chmod(0o750),
                  "group-readable deps/": lambda p, d: d.chmod(0o750)}
        if not ROOT_BYPASSES_MODES:  # a privileged runner can still write a read-only directory
            spoils["read-only {cache_dir}"] = lambda p, d: d.parent.chmod(0o500)
        for name, spoil in spoils.items():
            with self.subTest(spoil=name):
                self.assertTrue(unusable(spoil))
        self.assertFalse(unusable(lambda p, d: p.chmod(0o755)))  # what other Factonio writers create

    def _race_cold_probes(self, store: str, threads: int = 8) -> list[BaseException]:
        """Every exception the ``threads`` concurrent cold `probe_store_cow` workers raised (each must also finish)."""
        gate = threading.Barrier(threads)
        errors: list[BaseException] = []

        def probe(n: int) -> None:
            try:
                gate.wait(30)
                ds.probe_store_cow(Path(store), Path(store) / f"scratch-{n}")
            except BaseException as exc:  # any worker failure fails the test, not only DepCacheError
                errors.append(exc)

        workers = [threading.Thread(target=probe, args=(n,), daemon=True) for n in range(threads)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(30)
        self.assertEqual([w for w in workers if w.is_alive()], [], "a cold-probe worker did not finish")
        return errors

    def test_concurrent_cold_store_probes_never_race(self) -> None:
        for _ in range(5):
            with tempfile.TemporaryDirectory() as tmp, fake_cow():
                self.assertEqual(self._race_cold_probes(tmp), [])
                self.assertEqual(sorted(os.listdir(tmp)), [".cow-probe"])
                self.assertEqual(os.lstat(Path(tmp, ".cow-probe")).st_size, ds.PROBE_BYTES)
        with tempfile.TemporaryDirectory() as tmp, fake_cow():
            Path(tmp, ".cow-probe").write_bytes(b"short")
            with self.assertRaises(ds.DepCacheError) as ctx:
                ds.probe_store_cow(Path(tmp), Path(tmp) / "scratch")
            self.assertEqual(ctx.exception.reason, "cow_failed")

    def test_a_disabled_dep_cache_reports_disabled(self) -> None:
        with isolated_hermes_home() as home:
            dep = DepRepo(home, dep_cache={"trees": []})
            self.assertEqual(receipt(dep.setup()), ("disabled", None, 0, 0))
            self.assertEqual(normalize_setup_receipt({"ran": True, "ok": True})["dep_cache"]["status"], "disabled")


class TestSealVerifier(unittest.TestCase):
    """A miss is sealed only after the step changed nothing outside the tree and the staged clone verifies."""

    def _refused(self, extra: str, reason: str) -> None:
        with isolated_hermes_home() as home, fake_cow():
            dep = DepRepo(home, extra=extra)
            res = dep.setup()
            self.assertTrue(res["ok"], res)
            self.assertEqual(receipt(res), ("miss_not_cacheable", reason, 0, 0))
            self.assertEqual(dep.entries(), [])
            self.assertEqual([n for n in os.listdir(dep.store) if n.startswith(".tmp-")], [])

    def test_baked_checkout_path_refuses_the_seal(self) -> None:
        self._refused("open('node_modules/pkg/paths.txt', 'w').write('prefix=' + os.getcwd())", "baked_path")

    def test_escaping_and_protected_symlinks_refuse_the_seal(self) -> None:
        for target in ("/etc/passwd", "../../outside", "../.git/config", "../.factonio/harness.json",
                       "pkg/../../../x"):
            with self.subTest(target=target):
                self._refused(f"os.symlink({target!r}, 'node_modules/bad')", "unsafe_symlink")

    def test_symlink_chains_that_escape_reach_protected_dirs_or_loop_refuse_the_seal(self) -> None:
        chains = {
            "git": {"up": "..", "x": "up/.git"},
            "factonio": {"up": "..", "x": "up/.factonio/harness.json"},
            "case_folded": {"UP": "..", "x": "up/.GIT"},
            "escape": {"up": "..", "esc": "up/.."},
            "three_hops": {"a/b": "../..", "c": "a/b", "x": "c/node_modules/c/.git"},
            "self_loop": {"a": "a"},
            "cycle": {"a": "b", "b": "a"},
            "too_many_hops": {f"l{i}": f"l{i + 1}" for i in range(41)},
        }
        if sys.platform != "darwin":  # a real `UP` directory beside an `up` link needs a case-sensitive volume
            chains["exact_case"] = {"UP/x": "../..", "up": "safe", "danger": "UP/x/.git"}
        for name, links in chains.items():
            extra = "".join(f"os.makedirs(os.path.dirname('node_modules/{rel}'), exist_ok=True)\n"
                            f"os.symlink({target!r}, 'node_modules/{rel}')\n" for rel, target in links.items())
            with self.subTest(chain=name):
                self._refused(extra, "unsafe_symlink")

    def test_a_workspace_symlink_chain_seals_and_hydrates(self) -> None:
        extra = ("os.makedirs('node_modules/@scope', exist_ok=True)\n"
                 "os.symlink('../../packages/pkg', 'node_modules/@scope/pkg')\n"
                 "os.symlink('../@scope/pkg/bin.js', 'node_modules/.bin/cli')\n")
        with isolated_hermes_home() as home, fake_cow():
            dep = DepRepo(home, extra=extra)
            self.assertEqual(receipt(dep.setup()), ("miss_sealed", None, 0, 1))
            dep.reset()
            res = dep.setup()
            self.assertTrue(res["ok"], res)
            self.assertEqual((receipt(res), dep.runs()), (("hit", None, 1, 0), 1))
            self.assertEqual(os.readlink(dep.repo / "node_modules/.bin/cli"), "../@scope/pkg/bin.js")
            self.assertEqual(os.readlink(dep.repo / "node_modules/@scope/pkg"), "../../packages/pkg")

    def test_special_files_refuse_the_seal(self) -> None:
        self._refused("os.mkfifo('node_modules/pipe')", "special_file")

    def test_side_effects_outside_the_tree_refuse_the_seal(self) -> None:
        self._refused("open('generated.txt', 'w').write('x')", "step_side_effects")

    def test_the_logical_size_cap_refuses_the_seal(self) -> None:
        real = ds.validate_dep_cache
        with mock.patch.object(ds, "validate_dep_cache", lambda v: {**(real(v) or {}), "max_bytes": 8192}):
            self._refused("", "size_cap")
        tally = ds.Tally("node_modules", 10)
        tally.check("file", "a", None, 10)
        with self.assertRaises(ds.DepCacheError) as ctx:
            tally.check("file", "b", None, 1)
        self.assertEqual((ctx.exception.reason, tally.counts()["logical_bytes"]), ("size_cap", 11))

    def test_path_spellings_cover_realpath_and_the_private_alias(self) -> None:
        self.assertIn("/private/var/folders/x", ds.path_spellings(Path("/var/folders/x")))
        self.assertIn("/tmp/a", ds.path_spellings(Path("/private/tmp/a")))
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "f").write_bytes(b"..." + b"/USERS/Me/Repo" + b"...")
            fd = os.open(tmp, os.O_RDONLY)
            try:
                self.assertTrue(ds._file_has(fd, "f", [b"/users/me/repo"], True))
                self.assertFalse(ds._file_has(fd, "f", [b"/users/me/repo"], False))
            finally:
                os.close(fd)


class TestGoVendorTree(unittest.TestCase):
    """The ``go`` Stack Pack's default ``go mod vendor`` -> ``vendor`` tree: it caches with no manifest
    ``regenerable_dirs``, and every seal / hydration refusal still applies inside ``vendor/``."""

    def test_the_pack_default_and_a_declared_tree_seal_then_hit_without_rerunning_go(self) -> None:
        for dep_cache in ({}, {"trees": [GO_TREE]}):
            with self.subTest(dep_cache=dep_cache), isolated_hermes_home() as home, fake_cow():
                dep = GoVendorRepo(home, dep_cache)
                self.assertNotIn("regenerable_dirs", dep.manifest)
                self.assertEqual(hr.effective_stack_metadata(dep.manifest)["regenerable_dirs"], ["vendor"])
                res = dep.setup()
                self.assertTrue(res["ok"], res)
                self.assertEqual((receipt(res), dep.runs()), (("miss_sealed", None, 0, 1), 1))
                (key,) = dep.entries()
                meta = json.loads((dep.store / key / "meta.json").read_text())
                self.assertEqual((meta["tree"], meta["file_count"]), ("vendor", 2))
                dep.reset()
                res = dep.setup()
                self.assertTrue(res["ok"], res)
                self.assertEqual((receipt(res), dep.runs()), (("hit", None, 1, 0), 1))
                self.assertIn("golang.org/x/text", (dep.repo / "vendor/modules.txt").read_text())
                self.assertEqual(hr.facade()._git_ro(dep.repo, ["status", "--porcelain"]).stdout, "")
                dep.reset()
                (dep.repo / "go.sum").write_text("golang.org/x/text v0.15.0 h1:def=\n")
                _commit_all(dep.repo, "bump")
                self.assertEqual((receipt(dep.setup())[0], dep.runs()), ("miss_sealed", 2))

    def test_a_committed_v4_go_manifest_with_a_vendor_tree_passes_harness_check(self) -> None:
        with isolated_hermes_home() as home:
            dep = GoVendorRepo(home, {"trees": [GO_TREE]})
            self.assertEqual(dep.manifest["schema_version"], 4)
            code, out, _ = harness_cli()("harness", "check", str(dep.repo), "--json")
            payload = json.loads(out)
            self.assertEqual((code, payload["ok"]), (0, True), payload.get("errors"))

    def _refused(self, extra: str, reason: str) -> None:
        with isolated_hermes_home() as home, fake_cow():
            dep = GoVendorRepo(home, extra=extra)
            res = dep.setup()
            self.assertTrue(res["ok"], res)
            self.assertEqual((receipt(res), dep.entries()), (("miss_not_cacheable", reason, 0, 0), []))

    def test_unsafe_symlinks_special_files_and_baked_paths_refuse_the_seal(self) -> None:
        cases = {
            "absolute": {"bad": "/etc/passwd"}, "escaping": {"bad": "../../outside"},
            "git": {"bad": "../.git/config"}, "factonio": {"bad": "../.factonio/harness.json"},
            "git_chain": {"up": "..", "x": "up/.git"}, "loop": {"a": "b", "b": "a"},
        }
        for name, links in cases.items():
            extra = "".join(f"os.symlink({target!r}, 'vendor/{rel}')\n" for rel, target in links.items())
            with self.subTest(symlink=name):
                self._refused(extra, "unsafe_symlink")
        self._refused("os.mkfifo('vendor/pipe')", "special_file")
        self._refused("open('vendor/paths.txt', 'w').write('dir=' + os.getcwd())", "baked_path")

    def test_a_tracked_vendor_tree_is_never_hydrated(self) -> None:
        with isolated_hermes_home() as home, fake_cow():
            dep = GoVendorRepo(home)
            (dep.repo / ".gitignore").write_text("")
            (dep.repo / "vendor").mkdir()
            (dep.repo / "vendor" / "keep.txt").write_text("tracked")
            _commit_all(dep.repo, "vendored")
            shutil.rmtree(dep.repo / "vendor")
            self.assertEqual((receipt(dep.setup())[:2], dep.runs()), (("bypassed", "tracked_tree"), 1))

    def test_go_and_php_vendor_trees_together_are_ambiguous(self) -> None:
        with isolated_hermes_home() as home, fake_cow():
            dep = GoVendorRepo(home, stack=("go", "php"), steps=(("go", "mod", "vendor"), ("composer", "install")))
            res = dep.setup()
            self.assertTrue(res["ok"], res)
            self.assertEqual((receipt(res), dep.runs(), dep.entries()), (("bypassed", "ambiguous_step", 0, 0), 1, []))


class TestOutsideInventory(unittest.TestCase):
    """`dep_snapshot.outside_inventory`: the guard state plus every checkout entry outside the tree, bounded."""

    def _checkout(self, tmp: str) -> Path:
        root = Path(tmp)
        for rel in (".git/objects", "node_modules/pkg", "src/empty", "build"):
            (root / rel).mkdir(parents=True)
        (root / "src" / "a.py").write_text("a")
        (root / "build" / "out").write_text("o")
        os.symlink("a.py", root / "src" / "link")
        return root

    def test_records_every_outside_entry_but_the_tree_and_git(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = self._checkout(tmp)
            state, entries = ds.outside_inventory(root, "node_modules", lambda: ("guard",), float("inf")) or ((), {})
            self.assertEqual(state, ("guard",))
            self.assertEqual(sorted(entries), ["build", "build/out", "src", "src/a.py", "src/empty", "src/link"])
            self.assertEqual(entries["src/empty"][0], "dir")
            self.assertEqual(entries["src/link"][-1], "a.py")
            before = ds.outside_inventory(root, "node_modules", lambda: ("guard",), float("inf"))
            (root / "node_modules" / "pkg" / "i.js").write_text("inside")
            (root / ".git" / "objects" / "x").write_text("git dir")
            self.assertEqual(ds.outside_inventory(root, "node_modules", lambda: ("guard",), float("inf")), before)
            for change in (lambda: (root / "src" / "new").mkdir(), lambda: (root / "build" / "out").write_text("2"),
                           lambda: (root / "build" / "out").unlink()):
                change()
                after = ds.outside_inventory(root, "node_modules", lambda: ("guard",), float("inf"))
                self.assertNotEqual(after, before)
                before = after
            self.assertNotEqual(ds.outside_inventory(root, "node_modules", lambda: ("moved",), float("inf")), before)

    def test_fails_closed_when_it_cannot_be_established(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = self._checkout(tmp)
            self.assertIsNone(ds.outside_inventory(root, "node_modules", lambda: None, float("inf")))
            self.assertIsNone(ds.outside_inventory(root, "node_modules", lambda: (), 0.0))  # out of time
            self.assertIsNone(ds.outside_inventory(root / "missing", "node_modules", lambda: (), float("inf")))
            with mock.patch.object(ds, "MAX_INVENTORY_ENTRIES", 3):
                self.assertIsNone(ds.outside_inventory(root, "node_modules", lambda: (), float("inf")))
            with mock.patch.object(ds, "MAX_TREE_DEPTH", 0):
                self.assertIsNone(ds.outside_inventory(root, "node_modules", lambda: (), float("inf")))

    def test_a_pre_step_inventory_past_its_budget_share_runs_the_step_unsealed(self) -> None:
        with isolated_hermes_home() as home, fake_cow():
            dep = DepRepo(home)
            with mock.patch.object(ds, "INVENTORY_BUDGET_SHARE", 0.0):
                res = dep.setup()
            self.assertTrue(res["ok"], res)
            self.assertEqual((receipt(res), dep.runs(), dep.entries()),
                             (("miss_not_cacheable", "step_side_effects", 0, 0), 1, []))


class TestSnapshotPayload(unittest.TestCase):
    def test_grant_owner_write_adds_only_owner_bits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            top = Path(tmp, "tree")
            (top / "d" / "e").mkdir(parents=True)
            (top / "d" / "f").write_text("f")
            os.symlink("f", top / "d" / "link")
            (top / "d" / "f").chmod(0o404)
            (top / "d" / "e").chmod(0o050)
            (top / "d").chmod(0o555)
            with ds._open_dir(top) as fd:
                ds.grant_owner_write(fd)
            modes = {rel: stat.S_IMODE(os.lstat(top / rel).st_mode) for rel in ("d", "d/e", "d/f")}
            self.assertEqual(modes, {"d": 0o755, "d/e": 0o750, "d/f": 0o604})
            self.assertEqual(os.readlink(top / "d" / "link"), "f")

    def test_php_version_probe_fits_but_the_version_banner_never_did(self) -> None:
        def run(out: str) -> dict[str, Any]:
            return {"ok": True, "exit_code": 0, "timed_out": False, "stdout": out}

        self.assertEqual(ds.probe_line(run("8.3.6")), "8.3.6")  # php -r 'echo PHP_VERSION;'
        banner = ("PHP 8.3.6 (cli) (built: Apr 15 2024 19:21:47) (NTS)\nCopyright (c) The PHP Group\n"
                  "Zend Engine v4.3.6, Copyright (c) Zend Technologies\n"
                  "    with Zend OPcache v8.3.6, Copyright (c), by Zend Technologies\n")
        with self.assertRaises(ds.DepCacheError) as ctx:
            ds.probe_line(run(banner))
        self.assertEqual(ctx.exception.reason, "probe_failed")


class TestStoreLocksAndEviction(unittest.TestCase):
    def test_dropping_a_corrupt_entry_keeps_a_replacement_sealed_meanwhile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, key = Path(tmp), "k" * 64
            (store / key).mkdir()
            run = ds.DepCacheRun(mock.Mock(remove=hr.facade()._remove_temp_dir), [], store, {})
            corrupt = ds._identity(store / key)
            (store / key).rename(store / "aside")  # another run discards it and seals a replacement
            (store / key).mkdir()
            run.drop(store / key, key, corrupt)
            self.assertTrue((store / key).is_dir())
            run.drop(store / key, key, ds._identity(store / key))
            self.assertFalse(os.path.lexists(store / key))
            run.drop(store / key, key, corrupt)  # already gone: nothing to do

    def test_a_busy_store_bypasses_and_a_busy_entry_falls_back(self) -> None:
        with isolated_hermes_home() as home, fake_cow():
            dep = DepRepo(home)
            dep.setup()
            dep.reset()
            with ds.flocked(dep.store / ".store.lock", fcntl.LOCK_EX):
                self.assertEqual(receipt(dep.setup())[:2], ("bypassed", "lock_busy"))
            dep.reset()
            (key,) = dep.entries()
            with ds.flocked(dep.store / f"{key}.lock", fcntl.LOCK_EX):
                self.assertEqual(receipt(dep.setup())[:2], ("fallback", "lock_busy"))
            self.assertEqual((dep.runs(), dep.leftovers()), (3, []))

    def test_a_setup_without_cache_env_holds_its_store_root_in_use(self) -> None:
        with isolated_hermes_home() as home, fake_cow():
            seen = home / "inuse.txt"
            probe = (f"import fcntl, glob\nlocks = glob.glob({str(home)!r} + '/plugin-data/factonio/caches/*/.inuse.lock')\n"
                     "fd = os.open(locks[0], os.O_RDONLY)\n"
                     "try:\n    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB); held = 'free'\n"
                     "except BlockingIOError:\n    held = 'held'\n"
                     f"open({str(seen)!r}, 'w').write(f'{{held}} {{len(locks)}}')\n")
            dep = DepRepo(home, extra=probe)
            dep.write({"cache_env": dict.fromkeys(hr.effective_stack_metadata(dep.manifest)["cache_env"])})
            self.assertEqual(hr.effective_stack_metadata(dep.manifest)["cache_env"], {})
            self.assertEqual(receipt(dep.setup())[0], "miss_sealed")
            self.assertEqual(seen.read_text(), "held 1")
            fd = os.open(dep.store.parent / hr.INUSE_LOCK, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # released once setup ends
            finally:
                os.close(fd)

    def test_eviction_keeps_the_newest_entry_within_max_entries(self) -> None:
        with isolated_hermes_home() as home, fake_cow():
            dep = DepRepo(home, dep_cache={"max_entries": 1, "trees": [
                {"installer": [sys.executable, "install.py"], "dir": "node_modules", "lockfiles": ["deps.lock"]}]})
            dep.setup()
            first = dep.entries()
            dep.reset()
            (dep.repo / "deps.lock").write_text("v2")
            self.assertEqual(receipt(dep.setup())[0], "miss_sealed")
            self.assertEqual(len(dep.entries()), 1)
            self.assertNotEqual(dep.entries(), first)
            self.assertFalse(os.path.lexists(dep.store / f"{first[0]}.used"))

    def test_a_corrupt_entry_is_dropped_and_the_step_runs(self) -> None:
        for tamper in ("meta", "tree"):
            with self.subTest(tamper=tamper), isolated_hermes_home() as home, fake_cow():
                dep = DepRepo(home)
                dep.setup()
                dep.reset()
                (key,) = dep.entries()
                entry = dep.store / key
                entry.chmod(0o700)
                if tamper == "meta":
                    (entry / "meta.json").chmod(0o600)
                    (entry / "meta.json").write_text(json.dumps({"key": key}))
                else:
                    (entry / "tree" / "extra.js").write_text("planted")
                res = dep.setup()
                self.assertTrue(res["ok"], res)
                self.assertEqual((receipt(res), dep.runs()), (("fallback", "entry_corrupt", 0, 0), 2))
                self.assertEqual((dep.entries(), dep.leftovers()), ([], []))

    def test_a_cached_symlink_chain_into_git_is_never_hydrated(self) -> None:
        with isolated_hermes_home() as home, fake_cow():
            dep = DepRepo(home)
            dep.setup()
            dep.reset()
            (key,) = dep.entries()
            entry = dep.store / key
            entry.chmod(0o700)
            os.symlink("..", entry / "tree/up")
            os.symlink("up/.git", entry / "tree/x")
            meta = json.loads((entry / "meta.json").read_text())  # counts still match: only the chain is unsafe
            (entry / "meta.json").chmod(0o600)
            (entry / "meta.json").write_text(json.dumps({**meta, "symlink_count": meta["symlink_count"] + 2}))
            res = dep.setup()
            self.assertTrue(res["ok"], res)
            self.assertEqual((receipt(res), dep.runs()), (("fallback", "entry_corrupt", 0, 0), 2))
            self.assertEqual((dep.entries(), dep.leftovers()), ([], []))
            self.assertFalse(os.path.lexists(dep.repo / "node_modules/x"))


class TestMacOSClonefile(unittest.TestCase):
    """The ``clonefile`` branch with a patched ``ctypes`` call (no macOS CI runner)."""

    def _clonefile(self, effect: Any) -> Any:
        fn = mock.Mock(side_effect=effect)
        return mock.patch.object(ds.ctypes, "CDLL", return_value=mock.Mock(clonefile=fn)), fn

    def test_clonefile_passes_clone_nofollow_and_maps_errno(self) -> None:
        patch, fn = self._clonefile(lambda src, dst, flags: -1)
        with patch, mock.patch.object(ds.ctypes, "get_errno", return_value=errno.ENOTSUP):
            with self.assertRaises(OSError) as ctx:
                ds.clonefile("/a", "/b")
        fn.assert_called_once_with(b"/a", b"/b", 1)
        self.assertEqual((ctx.exception.errno, ds.os_reason(ctx.exception)), (errno.ENOTSUP, "cow_unsupported"))
        with mock.patch.object(ds.ctypes, "CDLL", return_value=object()), self.assertRaises(OSError) as missing:
            ds.clonefile("/a", "/b")
        self.assertEqual(missing.exception.errno, errno.ENOSYS)

    def test_the_post_clone_walk_rejects_an_escaping_symlink_and_removes_the_clone(self) -> None:
        def fake(src: bytes, dst: bytes, flags: int) -> int:
            os.mkdir(dst)
            os.symlink("../../../etc", os.path.join(dst, b"evil"))
            return 0

        patch, _ = self._clonefile(fake)
        with tempfile.TemporaryDirectory() as tmp, patch, mock.patch.object(ds.sys, "platform", "darwin"):
            src, dst = Path(tmp, "src"), Path(tmp, "dst")
            src.mkdir()
            with self.assertRaises(ds.DepCacheError) as ctx:
                ds.clone_tree(src, dst, "node_modules", None, hr.facade()._remove_temp_dir)
            self.assertEqual(ctx.exception.reason, "unsafe_symlink")
            self.assertFalse(os.path.lexists(dst))


class TestReceiptSurfaces(unittest.TestCase):
    def test_migrate_leaves_dep_cache_absent_and_null_validates_as_disabled(self) -> None:
        from factonio.harness import migrate_manifest
        from factonio.harness.schema import validate_manifest
        from tests._harness_fixtures import as_v2_manifest

        with isolated_hermes_home() as home:
            dep = DepRepo(home)
            v3 = {k: x for k, x in dep.manifest.items() if k != "dep_cache"}
            self.assertNotIn("dep_cache", migrate_manifest(as_v2_manifest(v3, setup_command=["make"])))
            self.assertEqual(validate_manifest({**v3, "dep_cache": None}), [])
            self.assertEqual(validate_manifest(dep.manifest), [])
            self.assertTrue(validate_manifest({**v3, "dep_cache": {"trees": [{"installer": ["x"], "dir": ".venv",
                                                                               "lockfiles": ["a"]}]}}))

    def test_check_harness_reports_the_fixed_key_dep_cache_receipt(self) -> None:
        from factonio.harness import check_harness

        with isolated_hermes_home() as home, fake_cow():
            dep = DepRepo(home)
            out = check_harness(str(dep.repo), run_doctor=True)
            self.assertEqual(out["setup"]["dep_cache"], {"status": "miss_sealed", "reason": None, "trees": 1,
                                                         "hydrated": 0, "sealed": 1})
            self.assertTrue(out["ok"], out["errors"])


if __name__ == "__main__":
    unittest.main()
