"""Lockfile-keyed copy-on-write ``dep_cache`` snapshots (`harness.dep_snapshot` shell over the pure `dep_policy`):
a matched setup step is served from a sealed snapshot (hit) or runs and is sealed (miss); every unsafe or
unsupported case falls back to running the step with a fixed receipt reason, and no byte copy ever counts.

Real-CoW cases run on a reflink filesystem (btrfs / XFS / APFS): they skip with a reason elsewhere unless
``FACTONIO_REQUIRE_COW_TESTS=1`` turns the skip into a failure; ``FACTONIO_COW_TEST_DIR`` picks the directory
(default `tempfile.gettempdir()`). Every other case swaps the clone primitive for a test-only fake.
"""

from __future__ import annotations

import ast
import contextlib
import errno
import fcntl
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _harnessed_repo, approve_test_repo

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


def _fake_ficlone(src_fd: int, dst_fd: int) -> None:
    """Test-only stand-in for FICLONE on filesystems without reflinks (a byte copy the module itself never does)."""
    os.lseek(src_fd, 0, os.SEEK_SET)
    while chunk := os.read(src_fd, 1 << 16):
        os.write(dst_fd, chunk)


def cow_supported(directory: str) -> bool:
    try:
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            src, dst = Path(tmp) / "a", Path(tmp) / "b"
            src.write_bytes(b"x" * 4096)
            with open(src, "rb") as s, open(dst, "wb") as d:
                fcntl.ioctl(d.fileno(), ds.FICLONE, s.fileno())
        return sys.platform.startswith("linux")
    except OSError:
        return False


class DepRepo:
    """A committed, owner-approved v3 harness whose one setup step is the `INSTALL` installer of ``node_modules``."""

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
        shutil.rmtree(self.repo / "node_modules")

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


class TestRealCopyOnWrite(unittest.TestCase):
    """Real reflinks on this host (btrfs / XFS): miss seals, hit hydrates real, owner-writable, unshared inodes."""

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
            real = ds._ficlone
            calls: list[int] = []

            def flaky(src: int, dst: int) -> None:
                calls.append(1)
                if len(calls) > 1:  # the pre-probe passes, the hydration clone fails
                    raise OSError(errno.EXDEV, "cross-device")
                real(src, dst)

            with mock.patch.object(ds, "_ficlone", flaky):
                res = dep.setup()
            self.assertEqual((receipt(res), dep.runs()), (("fallback", "cross_device", 0, 0), 2))
            self.assertEqual(dep.leftovers(), [])
            self.assertEqual(len(dep.entries()), 1)


class TestFailClosedBypass(unittest.TestCase):
    def test_unsupported_clones_bypass_and_the_step_runs(self) -> None:
        cases = ((errno.EXDEV, "cross_device"), (errno.EOPNOTSUPP, "cow_unsupported"), (errno.ENOSYS, "cow_unsupported"),
                 (errno.ENOTTY, "cow_unsupported"), (errno.EINVAL, "cow_unsupported"), (errno.EIO, "cow_failed"))
        for code, reason in cases:
            with self.subTest(code=code), isolated_hermes_home() as home:
                dep = DepRepo(home)
                with mock.patch.object(ds, "_ficlone", side_effect=OSError(code, os.strerror(code))):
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
            dep = DepRepo(home, tree("print('node 20')"))
            self.assertEqual(receipt(dep.setup())[0], "miss_sealed")
            dep.reset()
            dep.write({"dep_cache": tree("print('node 22')")})
            self.assertEqual(receipt(dep.setup())[0], "miss_sealed")
            self.assertEqual(len(dep.entries()), 2)
            for code in ("import sys; sys.exit(3)", "print('x' * 200)", "print('\\x07bell')"):
                with self.subTest(code=code):
                    dep.reset()
                    dep.write({"dep_cache": tree(code)})
                    self.assertEqual(receipt(dep.setup())[:2], ("bypassed", "probe_failed"))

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
            dep.store.mkdir(parents=True, mode=0o700)
            dep.store.chmod(0o755)
            self.assertEqual(receipt(dep.setup())[:2], ("bypassed", "store_unusable"))
            dep.store.chmod(0o700)
            dep.store.rmdir()
            dep.store.symlink_to(home)
            dep.reset()
            self.assertEqual(receipt(dep.setup())[:2], ("bypassed", "store_unusable"))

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


class TestStoreLocksAndEviction(unittest.TestCase):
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


class TestNoByteCopy(unittest.TestCase):
    BANNED = {"shutil.copy", "shutil.copy2", "shutil.copyfile", "shutil.copyfileobj", "shutil.copytree",
              "os.sendfile", "os.copy_file_range", "os.splice"}

    def test_the_dep_cache_shell_contains_no_byte_copy_call(self) -> None:
        tree = ast.parse(Path(ds.__file__).read_text(encoding="utf-8"))
        names = {f"{n.value.id}.{n.attr}" for n in ast.walk(tree)
                 if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}
        self.assertEqual(names & self.BANNED, set())
        imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
        self.assertEqual(imported & {"copy", "copy2", "copyfile", "copyfileobj", "copytree", "sendfile",
                                     "copy_file_range"}, set())
        self.assertNotIn("shutil", {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names})
        opens = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                 and n.func.id == "open"]
        self.assertEqual(opens, [], "write files only through os.open (meta.json, .cow-probe)")

    def test_the_scanner_catches_a_byte_copy(self) -> None:
        tree = ast.parse("import shutil\nshutil.copyfile(a, b)\nos.sendfile(1, 2, 0, 9)\n")
        names = {f"{n.value.id}.{n.attr}" for n in ast.walk(tree)
                 if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}
        self.assertEqual(names & self.BANNED, {"shutil.copyfile", "os.sendfile"})


class TestReceiptSurfaces(unittest.TestCase):
    def test_migrate_leaves_dep_cache_absent_and_null_validates_as_disabled(self) -> None:
        from factonio.harness import migrate_manifest_v2_to_v3
        from factonio.harness.schema import validate_manifest
        from tests._harness_fixtures import as_v2_manifest

        with isolated_hermes_home() as home:
            dep = DepRepo(home)
            v3 = {k: x for k, x in dep.manifest.items() if k != "dep_cache"}
            self.assertNotIn("dep_cache", migrate_manifest_v2_to_v3(as_v2_manifest(v3, setup_command=["make"])))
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
