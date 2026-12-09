"""Advisory storage diagnostics: `harness check --json` ``storage`` and `harness init --dry-run` ``storage_advisories``.

The shell gathers filesystem facts read-only (``stat`` / ``O_NOFOLLOW`` reads of the checkout; a CoW probe file only
below Factonio-owned ``work/`` and ``{cache_dir}``); the pure `profiles.storage_advisories` decides. Advisories
never change ``ok``, ``valid``, ``errors`` or ``warnings``. Real-CoW cases skip on hosts without reflinks unless
``FACTONIO_REQUIRE_COW_TESTS=1``; ``FACTONIO_COW_TEST_DIR`` picks the directory (default `tempfile.gettempdir()`).
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _git, _harnessed_repo, harness_cli

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.harness import bootstrap_verify_harness, check_harness
from factonio.harness import dep_snapshot as ds
from factonio.harness import storage as hd
from factonio.harness import profiles as hp
from factonio.harness import work_root as wr
from factonio.harness.approval import resolve_approval_key
from factonio.harness.runtime import cache_root_path
from factonio.config.config import get_root_hermes_home_path

STORAGE_KEYS = {"checkout_fs_matches_cache", "work_root_fs_matches_cache", "temp_is_memory_backed", "cow_clone",
                "js_lockfile_packages", "dep_cache_plan", "cargo_target_dir", "advisories"}
NEW_CODES = frozenset(hp.STORAGE_ADVISORY_CODES[5:])
MOUNTINFO = (
    "22 1 0:21 / / rw,relatime shared:1 - btrfs /dev/vda3 rw,subvol=/root\n"
    "35 22 0:32 / /tmp rw,nosuid shared:14 - tmpfs tmpfs rw,size=1024k\n"
    "36 22 0:33 / /mnt/my\\040disk rw shared:15 master:3 - ext4 /dev/vdb1 rw\n"
    "37 36 0:34 / /mnt/my\\040disk/ram rw - ramfs none rw\n"
)


def _tree(root: Path) -> dict[str, tuple[int, int, int]]:
    """``{rel: (mode, size, mtime_ns)}`` of every entry below ``root`` but ``.git`` (never followed)."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for name in [*dirnames, *filenames]:
            st = os.lstat(os.path.join(dirpath, name))
            out[os.path.relpath(os.path.join(dirpath, name), root)] = (st.st_mode, st.st_size, st.st_mtime_ns)
    return out


def _lockfile(count: int) -> str:
    return json.dumps({"lockfileVersion": 3, "packages": {"": {}, **{f"node_modules/p{i}": {} for i in range(count - 1)}}})


def _private_dirs(base: Path) -> tuple[Path, Path]:
    work, cache = base / "work", base / "cache"
    for d in (work, cache):
        d.mkdir(mode=0o700)
    return work, cache


def _clone_fn() -> str:
    return "clonefile" if sys.platform == "darwin" else "_ficlone"


class TestMountinfo(unittest.TestCase):
    def test_longest_mount_point_and_its_fs_type_decide(self) -> None:
        self.assertIs(hp.memory_backed_mount(MOUNTINFO, "/tmp/x"), True)
        self.assertIs(hp.memory_backed_mount(MOUNTINFO, "/tmp"), True)
        self.assertIs(hp.memory_backed_mount(MOUNTINFO, "/tmpfoo"), False)  # `/`, not the `/tmp` prefix
        self.assertIs(hp.memory_backed_mount(MOUNTINFO, "/home/u"), False)
        self.assertIs(hp.memory_backed_mount(MOUNTINFO, "/mnt/my disk/a"), False)  # `\040` decoded: ext4
        self.assertIs(hp.memory_backed_mount(MOUNTINFO, "/mnt/my disk/ram/a"), True)  # deeper ramfs wins
        self.assertIs(hp.memory_backed_mount(MOUNTINFO, "/mnt/my\\040disk/ram"), False)  # undecoded spelling

    def test_a_later_mount_on_the_same_point_wins_and_malformed_lines_are_skipped(self) -> None:
        stacked = MOUNTINFO + "40 35 0:40 / /tmp rw - xfs /dev/vdc rw\n"
        self.assertIs(hp.memory_backed_mount(stacked, "/tmp/a"), False)
        self.assertIsNone(hp.memory_backed_mount("garbage\n1 2 3 4\n1 2 3 4 /tmp - \n", "/tmp"))
        self.assertIsNone(hp.memory_backed_mount("", "/tmp"))

    def test_temp_is_memory_backed_reads_mountinfo_for_the_temp_realpath(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            info = Path(tmp, "mountinfo")
            info.write_text(f"1 0 0:1 / / rw - ext4 /dev/a rw\n2 1 0:2 / {os.path.realpath(tmp)} rw - tmpfs t rw\n")
            with mock.patch.object(hd, "_readonly_temp_dir", return_value=os.path.realpath(tmp)), \
                    mock.patch.object(hd.sys, "platform", "linux"):
                self.assertIs(hd.temp_is_memory_backed(info), True)
                self.assertIsNone(hd.temp_is_memory_backed(Path(tmp, "missing")))
            with mock.patch.object(hd, "_readonly_temp_dir", return_value=None), \
                    mock.patch.object(hd.sys, "platform", "linux"):
                self.assertIsNone(hd.temp_is_memory_backed(info))
            with mock.patch.object(hd.sys, "platform", "darwin"):
                self.assertIsNone(hd.temp_is_memory_backed(info))

    def test_the_temp_dir_is_resolved_without_tempfile_discovery(self) -> None:
        """The cached ``tempfile.tempdir`` wins; else the first usable env / fixed candidate; never a write."""
        with tempfile.TemporaryDirectory() as tmp:
            good, locked, link = Path(tmp, "good"), Path(tmp, "locked"), Path(tmp, "link")
            good.mkdir()
            locked.mkdir(mode=0o500)
            link.symlink_to(good)
            plain = Path(tmp, "file")
            plain.write_text("x")
            env = {"TMPDIR": str(plain), "TEMP": "", "TMP": str(link)}
            with mock.patch.object(hd.tempfile, "tempdir", None), mock.patch.dict(os.environ, env), \
                    mock.patch.object(hd.tempfile, "gettempdir", side_effect=AssertionError("gettempdir")):
                self.assertEqual(hd._readonly_temp_dir(), os.path.realpath(good))
                with mock.patch.dict(os.environ, {"TMP": ""}), mock.patch.object(hd, "TEMP_DIRS", (str(good),)):
                    self.assertEqual(hd._readonly_temp_dir(), os.path.realpath(good))
                    with mock.patch.object(hd.os, "access", return_value=False):
                        self.assertIsNone(hd._readonly_temp_dir())
                with mock.patch.dict(os.environ, {"TMP": ""}), mock.patch.object(hd, "TEMP_DIRS", ()):
                    self.assertIsNone(hd._readonly_temp_dir())
                if os.geteuid() != 0:  # root ignores the missing write bit
                    with mock.patch.dict(os.environ, {"TMPDIR": str(locked)}):
                        self.assertEqual(hd._readonly_temp_dir(), os.path.realpath(good))
                with mock.patch.object(hd.tempfile, "tempdir", str(link)):
                    self.assertEqual(hd._readonly_temp_dir(), os.path.realpath(good))
                with mock.patch.object(hd.tempfile, "tempdir", str(plain)):
                    self.assertIsNone(hd._readonly_temp_dir())
                for cached in (os.fsencode(link), link):  # stdlib accepts bytes / path-like; the result is str
                    with mock.patch.object(hd.tempfile, "tempdir", cached):
                        self.assertEqual(hd._readonly_temp_dir(), os.path.realpath(good))
                with mock.patch.object(hd.tempfile, "tempdir", 3):
                    self.assertIsNone(hd._readonly_temp_dir())


class TestProbeCow(unittest.TestCase):
    def test_real_cow_is_supported_and_leaves_nothing_behind(self) -> None:
        base = os.environ.get("FACTONIO_COW_TEST_DIR") or tempfile.gettempdir()
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            work, cache = _private_dirs(Path(tmp))
            verdict = ds.probe_cow(work, cache)
            self.assertEqual((os.listdir(work), os.listdir(cache)), ([], []))
        if verdict != "supported":
            if os.environ.get("FACTONIO_REQUIRE_COW_TESTS") == "1":
                self.fail(f"FACTONIO_REQUIRE_COW_TESTS=1 but probe_cow in {base} -> {verdict}")
            self.skipTest(f"no copy-on-write in {base} ({verdict})")
        self.assertEqual(verdict, "supported")

    def test_clone_errors_map_to_fixed_verdicts_and_clean_up(self) -> None:
        cases = {errno.EXDEV: "cross_device", errno.EOPNOTSUPP: "unsupported", errno.ENOSYS: "unsupported",
                 errno.EACCES: "unknown"}
        for code, verdict in cases.items():
            with self.subTest(errno=code), tempfile.TemporaryDirectory() as tmp:
                work, cache = _private_dirs(Path(tmp))
                with mock.patch.object(ds, _clone_fn(), side_effect=OSError(code, os.strerror(code))):
                    self.assertEqual(ds.probe_cow(work, cache), verdict)
                self.assertEqual((os.listdir(work), os.listdir(cache)), ([], []))

    def test_a_platform_without_cow_is_unsupported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work, cache = _private_dirs(Path(tmp))
            with mock.patch.object(ds, "_cow_platform", side_effect=ds.DepCacheError("cow_unsupported")):
                self.assertEqual(ds.probe_cow(work, cache), "unsupported")
            self.assertEqual((os.listdir(work), os.listdir(cache)), ([], []))

    def test_unsafe_or_absent_roots_are_unknown_and_never_written(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work, cache = _private_dirs(Path(tmp))
            target = Path(tmp, "target")
            target.mkdir(mode=0o700)
            Path(tmp, "link").symlink_to(target)
            shared = Path(tmp, "shared")
            shared.mkdir(mode=0o750)
            for bad in (Path(tmp, "link"), shared, Path(tmp, "absent"), Path(tmp, "file")):
                Path(tmp, "file").write_text("x")
                with self.subTest(root=bad.name):
                    self.assertEqual(ds.probe_cow(bad, cache), "unknown")
                    self.assertEqual(ds.probe_cow(work, bad), "unknown")
            self.assertEqual((os.listdir(work), os.listdir(cache), os.listdir(target), os.listdir(shared)),
                             ([], [], [], []))

    def test_an_anchored_probe_never_traverses_an_unsafe_ancestor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            anchor = Path(tmp, "P")
            anchor.mkdir(mode=0o700)
            work, caches, target = anchor / "work", anchor / "caches", Path(tmp, "target")
            for d in (work, target, target / "id"):
                d.mkdir(mode=0o700)
            caches.symlink_to(target)  # the leaf `caches/id` itself is a private real directory
            with mock.patch.object(ds, _clone_fn()) as clone:
                for root, base in ((caches / "id", anchor), (Path(tmp, "elsewhere"), anchor),
                                   (anchor / ".." / "target" / "id", anchor), (anchor, anchor)):
                    with self.subTest(root=str(root)):
                        self.assertEqual(ds.probe_cow(work, root, base), "unknown")
                caches.unlink()
                caches.mkdir(mode=0o700)
                (caches / "id").mkdir(mode=0o700)
                for d, mode in ((anchor, 0o777), (caches, 0o750)):
                    d.chmod(mode)
                    with self.subTest(loose=d.name):
                        self.assertEqual(ds.probe_cow(work, caches / "id", anchor), "unknown")
                    d.chmod(0o700)
                anchor.chmod(0o755)  # <P> only refuses group/other write
                self.assertEqual(ds.probe_cow(work, caches / "id", anchor), "supported")
            self.assertEqual(clone.call_count, 1)
            self.assertEqual((os.listdir(work), os.listdir(caches / "id"), os.listdir(target / "id")), ([], [], []))


class TestLockfileFacts(unittest.TestCase):
    def facts(self, root: Path, commands: Any = ("npm ci",), cache_env: Any = None) -> dict[str, Any]:
        return hd.storage_repo_facts(root, list(commands), cache_env or {})

    def test_package_counts_and_the_npm_threshold(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for count, large in ((999, []), (1000, ["large_npm_repo_consider_pnpm_or_bun"])):
                (root / "package-lock.json").write_text(_lockfile(count))
                facts = self.facts(root)
                self.assertEqual((facts["js_lockfile_packages"], facts["js_lockfile_over_cap"]), (count, False))
                self.assertEqual(hp.storage_advisories(facts), large)
                self.assertEqual(hp.storage_advisories(self.facts(root, ("pnpm install",))), [])

    def test_an_oversized_lockfile_is_large_without_being_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp, "package-lock.json")
            with open(lock, "wb") as fh:
                fh.truncate(hd.LOCKFILE_CAP_BYTES + 1)  # sparse: no disk, and never loaded into memory
            real_read, read = os.read, []

            def counting_read(fd: int, n: int) -> bytes:
                read.append(n)
                return real_read(fd, n)

            with mock.patch.object(hd.os, "read", counting_read):
                facts = self.facts(Path(tmp))
            self.assertEqual((facts["js_lockfile_packages"], facts["js_lockfile_over_cap"]), (None, True))
            self.assertLessEqual(sum(read), hd.PACKAGE_JSON_CAP_BYTES + 1)  # only the (absent) package.json path
            self.assertEqual(hp.storage_advisories(facts), ["large_npm_repo_consider_pnpm_or_bun"])

    def test_the_read_is_capped_even_when_the_file_grows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "f")
            path.write_bytes(b"x" * 10)
            self.assertEqual(hd.read_capped_nofollow(path, 10), (b"x" * 10, False))
            self.assertEqual(hd.read_capped_nofollow(path, 9), (None, True))
            real_fstat = os.fstat
            with mock.patch.object(hd.os, "fstat", lambda fd: os.stat_result((*real_fstat(fd)[:6], 0, *real_fstat(fd)[7:]))):
                self.assertEqual(hd.read_capped_nofollow(path, 9), (None, True))  # st_size lies: still capped

    def test_symlinks_fifos_and_invalid_json_report_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            root = Path(tmp)
            Path(outside, "real.json").write_text(_lockfile(1500))
            (root / "package-lock.json").symlink_to(Path(outside, "real.json"))
            self.assertEqual(self.facts(root)["js_lockfile_packages"], None)
            (root / "package-lock.json").unlink()
            os.mkfifo(root / "package-lock.json")
            self.assertEqual(self.facts(root)["js_lockfile_packages"], None)  # returns at once, never blocks
            (root / "package-lock.json").unlink()
            for text in ("{not json", '{"packages": []}', '{"lockfileVersion": 1, "dependencies": {}}', "[]"):
                (root / "package-lock.json").write_text(text)
                self.assertEqual(self.facts(root)["js_lockfile_packages"], None, text)

    def test_playwright_use_and_its_opt_in(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "package.json").write_text(json.dumps({"devDependencies": {"@playwright/test": "1.49.0"}}))
            self.assertEqual(hp.storage_advisories(self.facts(root, ())), ["playwright_browsers_cache_opt_in"])
            opted = self.facts(root, (), {"PLAYWRIGHT_BROWSERS_PATH": "{cache_dir}/ms-playwright"})
            self.assertEqual(hp.storage_advisories(opted), [])
            (root / "package.json").write_text("{}")
            self.assertTrue(self.facts(root, ("npx playwright install --with-deps",))["playwright"])
            self.assertFalse(self.facts(root, ("npm ci",))["playwright"])


@contextlib.contextmanager
def _npm_repo() -> Iterator[tuple[Path, Path]]:
    """``(home, repo)``: a committed, approved harness whose checkout has a 1,500-package npm lockfile, a Playwright
    dev dependency and an ``npm ci`` launch command."""
    with isolated_hermes_home() as home:
        repo = _harnessed_repo(home)
        (repo / "package-lock.json").write_text(_lockfile(1500))
        (repo / "package.json").write_text(json.dumps({"devDependencies": {"@playwright/test": "1.49.0"}}))
        manifest_path = repo / ".factonio" / "harness.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["phases"]["launch"] = ["npm ci"]
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
        _commit_all(repo, "npm")
        yield home, repo


class TestHarnessCheckStorage(unittest.TestCase):
    def test_storage_is_reported_read_only_and_never_changes_the_verdict(self) -> None:
        with _npm_repo() as (_home, repo):
            before = _tree(repo)
            res = check_harness(str(repo))
            self.assertEqual(_tree(repo), before)
            self.assertEqual(_git(repo, "status", "--porcelain", "--ignored"), "")
            storage = res["storage"]
            self.assertEqual(set(storage), STORAGE_KEYS)
            self.assertEqual(storage["js_lockfile_packages"], 1500)
            self.assertIn(storage["cow_clone"], ("supported", "unsupported", "cross_device", "unknown"))
            self.assertIn("large_npm_repo_consider_pnpm_or_bun", storage["advisories"])
            self.assertIn("playwright_browsers_cache_opt_in", storage["advisories"])
            with mock.patch("factonio.harness.storage_diagnostics", return_value={}):
                bare = check_harness(str(repo))
            for key in ("ok", "valid", "errors", "warnings"):
                self.assertEqual(res[key], bare[key], key)

    def test_filesystem_mismatches_become_advisories(self) -> None:
        with _npm_repo() as (_home, repo):
            with mock.patch.object(hd, "checkout_device", return_value=-1):
                storage = check_harness(str(repo))["storage"]
            self.assertIs(storage["checkout_fs_matches_cache"], False)
            self.assertEqual(storage["advisories"][0], "cross_fs_checkout_cache")
            with mock.patch.object(hd, "probe_cow", return_value="cross_device"):
                self.assertIn("cow_unavailable", check_harness(str(repo))["storage"]["advisories"])

    @unittest.skipUnless(sys.platform.startswith("linux"), "resolves descriptors through /proc/self/fd")
    def test_a_cow_probe_writes_only_below_factonio_roots(self) -> None:
        with _npm_repo() as (_home, repo):
            work = wr.work_root_path()
            cache = cache_root_path(get_root_hermes_home_path(), resolve_approval_key(str(repo)))
            for d in (work.parent, work, cache.parent, cache):  # private, as Factonio creates them (any umask)
                d.mkdir(parents=True, exist_ok=True)
                d.chmod(0o700)
            seen: list[str] = []
            real_open = os.open

            def spy_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
                if flags & os.O_CREAT:
                    seen.append(os.path.join(os.readlink(f"/proc/self/fd/{kwargs['dir_fd']}"), str(path))
                                if kwargs.get("dir_fd") is not None else os.path.abspath(path))
                return real_open(path, flags, *args, **kwargs)

            before = (_tree(repo), os.listdir(work), os.listdir(cache))
            with mock.patch.object(ds.os, "open", spy_open):
                storage = check_harness(str(repo))["storage"]
            self.assertEqual((_tree(repo), os.listdir(work), os.listdir(cache)), before)
            self.assertNotEqual(storage["cow_clone"], "unknown")
            self.assertTrue(seen)
            roots = (os.path.realpath(work), os.path.realpath(cache))
            self.assertTrue(all(os.path.dirname(os.path.realpath(p)) in roots for p in seen), seen)
            self.assertIs(storage["work_root_fs_matches_cache"], True)

    def test_a_cold_temp_dir_cache_never_writes_a_checkout_tmpdir(self) -> None:
        """``tempfile.gettempdir`` on a cold cache creates a probe file in ``$TMPDIR``; the check must not."""
        with _npm_repo() as (_home, repo):
            root = os.path.realpath(repo)
            writes: list[str] = []
            real_open = os.open

            def spy_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
                if flags & (os.O_CREAT | os.O_WRONLY | os.O_RDWR) and kwargs.get("dir_fd") is None:
                    full = os.path.realpath(os.fsdecode(path))
                    if full == root or full.startswith(root + os.sep):
                        writes.append(full)
                return real_open(path, flags, *args, **kwargs)

            cached = tempfile.tempdir
            tempfile.tempdir = None
            try:
                with mock.patch.dict(os.environ, {"TMPDIR": str(repo)}), mock.patch.object(os, "open", spy_open):
                    storage = check_harness(str(repo))["storage"]
                resolved = tempfile.tempdir
            finally:
                tempfile.tempdir = cached
            self.assertEqual((writes, resolved), ([], None))
            self.assertIn(storage["temp_is_memory_backed"], (True, False, None))

    def test_a_bytes_cached_temp_dir_never_breaks_the_check(self) -> None:
        with _npm_repo() as (_home, repo):
            with mock.patch.object(tempfile, "tempdir", os.fsencode(tempfile.gettempdir())):
                res = check_harness(str(repo))
            self.assertEqual((res["ok"], res["valid"]), (True, True))
            self.assertIn(res["storage"]["temp_is_memory_backed"], (True, False, None))

    def _assert_no_probe_through(self, repo: Path, targets: tuple[Path, ...]) -> None:
        """``check_harness`` reports ``cow_clone`` ``unknown`` with no ``O_CREAT`` anywhere (no probe at all), the
        checkout and every directory below ``targets`` unchanged."""
        created: list[Any] = []
        real_open = os.open

        def spy_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
            if flags & os.O_CREAT:
                created.append(path)
            return real_open(path, flags, *args, **kwargs)

        before = [_tree(repo), *(_tree(t) for t in targets)]
        with mock.patch.object(ds.os, "open", spy_open), mock.patch.object(ds, _clone_fn()) as clone:
            storage = check_harness(str(repo))["storage"]
        self.assertEqual(storage["cow_clone"], "unknown")
        self.assertEqual((created, clone.call_count), ([], 0))
        self.assertEqual([_tree(repo), *(_tree(t) for t in targets)], before)

    def _private_roots(self, repo: Path) -> tuple[Path, Path]:
        """``(<P>, {cache_dir})`` with ``<P>``, ``work/``, ``caches/`` and ``{cache_dir}`` all real ``0700``."""
        work = wr.work_root_path()
        cache = cache_root_path(get_root_hermes_home_path(), resolve_approval_key(str(repo)))
        for d in (work.parent, work, cache.parent, cache):
            d.mkdir(parents=True, exist_ok=True)
            d.chmod(0o700)
        return work.parent, cache

    def test_a_symlinked_plugin_data_root_is_never_probed_through(self) -> None:
        with _npm_repo() as (home, repo):
            plugin, _cache = self._private_roots(repo)
            external = home / "external"
            plugin.rename(external)
            plugin.symlink_to(external)  # work/ and caches/<id>/ stay private real directories behind it
            self._assert_no_probe_through(repo, (external,))

    def test_a_symlinked_caches_dir_into_the_checkout_is_never_probed_through(self) -> None:
        with _npm_repo() as (_home, repo):
            _plugin, cache = self._private_roots(repo)
            inside = repo / "probe-target"
            inside.mkdir(mode=0o700)
            cache.rename(inside / cache.name)
            cache.parent.rmdir()
            cache.parent.symlink_to(inside)
            self._assert_no_probe_through(repo, (inside,))

    def test_world_writable_plugin_data_or_caches_dirs_are_never_probed_through(self) -> None:
        for loose in ("plugin", "caches"):
            with self.subTest(loose=loose), _npm_repo() as (_home, repo):
                plugin, cache = self._private_roots(repo)
                (plugin if loose == "plugin" else cache.parent).chmod(0o777)
                self._assert_no_probe_through(repo, (plugin,))

    def test_an_unusable_work_root_is_a_fallback_advisory_and_never_written_through(self) -> None:
        with _npm_repo() as (home, repo):
            work = wr.work_root_path()
            elsewhere = home / "elsewhere"
            elsewhere.mkdir(mode=0o700)
            work.parent.mkdir(parents=True, exist_ok=True)
            work.symlink_to(elsewhere)
            storage = check_harness(str(repo))["storage"]
            self.assertIsNone(storage["work_root_fs_matches_cache"])
            self.assertEqual(storage["cow_clone"], "unknown")
            self.assertIn("work_root_fallback", storage["advisories"])
            self.assertEqual(os.listdir(elsewhere), [])
            work.unlink()
            work.mkdir(mode=0o750)
            self.assertIn("work_root_fallback", check_harness(str(repo))["storage"]["advisories"])
            self.assertEqual(stat.S_IMODE(os.lstat(work).st_mode), 0o750)

    def test_cli_json_and_text_modes(self) -> None:
        with _npm_repo() as (_home, repo):
            run = harness_cli()
            code, out, _ = run("harness", "check", str(repo), "--json")
            self.assertEqual(code, 0, out)
            self.assertIn("large_npm_repo_consider_pnpm_or_bun", json.loads(out)["storage"]["advisories"])
            code, out, _ = run("harness", "check", str(repo))
            self.assertEqual(code, 0, out)
            lines = [line.strip() for line in out.splitlines() if line.strip().startswith("advisory:")]
            self.assertIn("large_npm_repo_consider_pnpm_or_bun", " ".join(lines))
            self.assertTrue(all(line.split()[1] in hp.STORAGE_ADVISORY_CODES for line in lines), lines)


class TestHarnessInitStorageAdvisories(unittest.TestCase):
    def test_dry_run_reports_static_advisories_and_writes_nothing(self) -> None:
        with isolated_hermes_home() as home:
            repo = home / "web"
            repo.mkdir()
            _git(repo, "init", "-q")
            (repo / "package.json").write_text(json.dumps({"name": "web", "scripts": {"test": "playwright test"},
                                                           "devDependencies": {"@playwright/test": "1.49.0"}}))
            (repo / "package-lock.json").write_text(_lockfile(1200))
            (repo / "index.js").write_text("module.exports = 1\n")
            _commit_all(repo, "web")
            before = _tree(repo)
            res = bootstrap_verify_harness(str(repo), dry_run=True)
            self.assertEqual(_tree(repo), before)
            self.assertEqual(res["storage_advisories"],
                             ["large_npm_repo_consider_pnpm_or_bun", "playwright_browsers_cache_opt_in"])
            code, out, _ = harness_cli()("harness", "init", str(repo), "--dry-run", "--json")
            self.assertEqual(code, 0, out)
            self.assertEqual(json.loads(out)["storage_advisories"], res["storage_advisories"])
            code, out, _ = harness_cli()("harness", "init", str(repo), "--dry-run")
            self.assertIn("advisory: large_npm_repo_consider_pnpm_or_bun", out)
            self.assertEqual(_tree(repo), before)
            (repo / "package-lock.json").write_text(_lockfile(10))
            (repo / "package.json").write_text(json.dumps({"name": "web"}))
            self.assertEqual(bootstrap_verify_harness(str(repo), dry_run=True)["storage_advisories"], [])


def _effective(manifest: dict[str, Any]) -> dict[str, Any]:
    from factonio.harness.runtime import effective_pack_dep_trees, effective_stack_metadata

    return {**effective_stack_metadata(manifest), "pack_trees": effective_pack_dep_trees(manifest)}


def _v4(stack: list[str], argvs: list[list[str]], **kw: Any) -> dict[str, Any]:
    return {"schema_version": 4, "stack": stack, "setup_steps": [{"cwd": ".", "argv": a} for a in argvs], **kw}


class TestWarmCacheFacts(unittest.TestCase):
    """`storage.warm_cache_facts` / `cargo_config_wrapper`: read-only, leak-free facts; unknown is ``None``."""

    def test_rust_facts_and_cargo_target_dir_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = _v4(["rust"], [["cargo", "fetch"]])
            facts = hd.warm_cache_facts(root, manifest, _effective(manifest))
            self.assertEqual((facts["cargo_manifest"], facts["cargo_wrapper"], facts["cargo_target_dir"]),
                             (False, None, None))
            (root / "Cargo.toml").write_text("[package]\nname = \"x\"\n")
            facts = hd.warm_cache_facts(root, manifest, _effective(manifest))
            self.assertEqual(facts, {
                "setup_steps_count": 1, "effective_cache_env_keys": ["CARGO_TARGET_DIR", "SCCACHE_DIR"],
                "dep_cache_plan": "disabled", "dep_cache_default_plan": 0, "uv_steps": 0, "uv_steps_unpinned": 0,
                "go_module": False, "cargo_manifest": True, "cargo_wrapper": False, "cargo_target_dir": "shared"})
            self.assertEqual(hp.storage_advisories(facts), ["sccache_not_wired"])
            opted = {**manifest, "cache_env": {"CARGO_TARGET_DIR": None}}
            facts = hd.warm_cache_facts(root, opted, _effective(opted))
            self.assertEqual(facts["cargo_target_dir"], "unset")
            self.assertEqual(hp.storage_advisories(facts), ["cargo_target_dir_opt_in", "sccache_not_wired"])
            slotted = {**_effective(manifest), "slotted_cache_env": ["CARGO_TARGET_DIR"]}
            self.assertEqual(hd.warm_cache_facts(root, manifest, slotted)["cargo_target_dir"], "slotted")
            for wired in (["env", "RUSTC_WRAPPER=sccache", "cargo", "fetch"],
                          ["env", "RUSTC_WORKSPACE_WRAPPER=sccache", "cargo", "fetch"]):
                m = _v4(["rust"], [wired])
                self.assertIs(hd.warm_cache_facts(root, m, _effective(m))["cargo_wrapper"], True, wired)
            hooked = {**manifest, "hooks": [{"name": "t", "kind": "custom", "command": "RUSTC_WRAPPER=sccache cargo t"}]}
            self.assertIs(hd.warm_cache_facts(root, hooked, _effective(hooked))["cargo_wrapper"], True)
            argv_hook = {**manifest, "hooks": [{"name": "t", "command": ["env", "RUSTC_WRAPPER=sccache", "cargo"]}]}
            self.assertIs(hd.warm_cache_facts(root, argv_hook, _effective(argv_hook))["cargo_wrapper"], True)
            phased = {**manifest, "phases": {"drive": ["RUSTC_WRAPPER=sccache cargo test"]}}
            self.assertIs(hd.warm_cache_facts(root, phased, _effective(phased))["cargo_wrapper"], True)

    def test_cargo_config_wrapper_is_unknown_unless_safely_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            root = Path(tmp)
            self.assertIs(hd.cargo_config_wrapper(root), False)
            cargo = root / ".cargo"
            cargo.mkdir()
            self.assertIs(hd.cargo_config_wrapper(root), False)
            wired = '[build]\nrustc-wrapper = "sccache"\n'
            for name in hd.CARGO_CONFIG_NAMES:
                (cargo / name).write_text(wired)
                self.assertIs(hd.cargo_config_wrapper(root), True, name)
                (cargo / name).write_text("[build]\njobs = 4\n")
                self.assertIs(hd.cargo_config_wrapper(root), False, name)
                (cargo / name).unlink()
            Path(outside, "config.toml").write_text(wired)
            (cargo / "config.toml").symlink_to(Path(outside, "config.toml"))
            self.assertIsNone(hd.cargo_config_wrapper(root))
            (cargo / "config.toml").unlink()
            (cargo / "config.toml").mkdir()
            self.assertIsNone(hd.cargo_config_wrapper(root))
            (cargo / "config.toml").rmdir()
            os.mkfifo(cargo / "config.toml")
            self.assertIsNone(hd.cargo_config_wrapper(root))  # O_NONBLOCK: never stalls
            (cargo / "config.toml").unlink()
            for text in ("[build\nrustc-wrapper = 1", "\udcff"):
                (cargo / "config.toml").write_bytes(text.encode("utf-8", "surrogateescape"))
                self.assertIsNone(hd.cargo_config_wrapper(root), text)
            with open(cargo / "config.toml", "wb") as fh:
                fh.write(wired.encode())
                fh.truncate(hd.CARGO_CONFIG_CAP_BYTES + 1)
            self.assertIsNone(hd.cargo_config_wrapper(root))
            (cargo / "config").write_text(wired)  # one config sets it: known even beside an unknown one
            self.assertIs(hd.cargo_config_wrapper(root), True)
            (cargo / "config.toml").unlink()
            (cargo / "config").unlink()
            cargo.rmdir()
            Path(outside, "cargo").mkdir()
            Path(outside, "cargo", "config.toml").write_text(wired)
            cargo.symlink_to(Path(outside, "cargo"))
            self.assertIsNone(hd.cargo_config_wrapper(root))
            cargo.unlink()
            cargo.write_text("x")
            self.assertIsNone(hd.cargo_config_wrapper(root))
            with mock.patch.object(hd.os, "lstat", side_effect=PermissionError(errno.EACCES, "denied")):
                self.assertIsNone(hd.cargo_config_wrapper(root))
            with mock.patch.object(hd, "_toml_loads", None):
                cargo.unlink()
                cargo.mkdir()
                (cargo / "config.toml").write_text(wired)
                self.assertIsNone(hd.cargo_config_wrapper(root))

    def test_an_unknown_wrapper_never_warrants_sccache_not_wired(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Cargo.toml").write_text("")
            (root / ".cargo").mkdir()
            (root / ".cargo" / "config.toml").write_text("not = [toml")
            manifest = _v4(["rust"], [["cargo", "fetch"]])
            facts = hd.warm_cache_facts(root, manifest, _effective(manifest))
            self.assertIsNone(facts["cargo_wrapper"])
            self.assertEqual(hp.storage_advisories(facts), [])

    def test_go_and_symlinked_or_directory_manifests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            root = Path(tmp)
            manifest = _v4(["go"], [["go", "mod", "download"]], cache_env={"GOMODCACHE": None})
            Path(outside, "go.mod").write_text("module x\n")
            Path(outside, "Cargo.toml").write_text("")
            (root / "go.mod").symlink_to(Path(outside, "go.mod"))
            (root / "Cargo.toml").mkdir()
            facts = hd.warm_cache_facts(root, manifest, _effective(manifest))
            self.assertEqual((facts["go_module"], facts["cargo_manifest"], facts["cargo_target_dir"]),
                             (False, False, None))
            self.assertEqual(hp.storage_advisories(facts), [])
            (root / "go.mod").unlink()
            (root / "go.mod").write_text("module x\n")
            facts = hd.warm_cache_facts(root, manifest, _effective(manifest))
            self.assertEqual(hp.storage_advisories(facts), ["go_cache_opt_in"])
            full = _v4(["go"], [["go", "mod", "download"]])
            self.assertEqual(hp.storage_advisories(hd.warm_cache_facts(root, full, _effective(full))), [])

    def test_uv_steps_and_an_empty_cache_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            off = {k: None for k in ("PIP_CACHE_DIR", "UV_CACHE_DIR", "MYPY_CACHE_DIR", "RUFF_CACHE_DIR")}
            manifest = _v4(["python"], [["uv", "sync", "--frozen"], ["uv", "pip", "install", "--link-mode=clone"]],
                           cache_env=off)
            facts = {**hd.warm_cache_facts(root, manifest, _effective(manifest)), "cow_clone": "supported"}
            self.assertEqual((facts["uv_steps"], facts["uv_steps_unpinned"], facts["effective_cache_env_keys"]),
                             (2, 1, []))
            self.assertEqual(hp.storage_advisories(facts),
                             ["setup_without_cache_env", "uv_cache_opt_in", "uv_link_mode_clone"])
            warm = _v4(["python"], [["uv", "sync", "--frozen", "--link-mode=clone"]])
            facts = {**hd.warm_cache_facts(root, warm, _effective(warm)), "cow_clone": "supported"}
            self.assertEqual(hp.storage_advisories(facts), [])

    def test_dep_cache_plan_states(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = _v4(["node"], [["npm", "ci"]])
            cases = ((base, "disabled", ["dep_cache_opt_in"]), ({**base, "dep_cache": None}, "disabled",
                                                                 ["dep_cache_opt_in"]),
                     ({**base, "dep_cache": {}}, "planned", []), ({**base, "dep_cache": {"trees": []}}, "unmatched",
                                                                  ["dep_cache_unmatched"]),
                     ({**base, "setup_steps": [{"cwd": ".", "argv": ["npm", "ci"]}] * 2, "dep_cache": {}},
                      "unmatched", ["dep_cache_unmatched"]),
                     ({**base, "dep_cache": {"trees": [{"installer": ["yarn", "install"], "dir": "node_modules",
                                                        "lockfiles": ["yarn.lock"]}]}},
                      "unmatched", ["dep_cache_unmatched"]))
            for i, (manifest, plan, codes) in enumerate(cases):
                with self.subTest(case=i):
                    facts = {**hd.warm_cache_facts(root, manifest, _effective(manifest)), "cow_clone": "unknown"}
                    self.assertEqual(facts["dep_cache_plan"], plan)
                    self.assertEqual(hp.storage_advisories(facts), codes)
            facts = {**hd.warm_cache_facts(root, base, _effective(base)), "cow_clone": "unsupported"}
            self.assertEqual(hp.storage_advisories(facts), ["cow_unavailable"])
            unmatched = _v4(["node"], [["pnpm", "install"]])
            self.assertEqual(hd.warm_cache_facts(root, unmatched, _effective(unmatched))["dep_cache_default_plan"], 0)

    def test_an_invalid_manifest_has_only_unknown_facts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Cargo.toml").write_text("")
            (root / "go.mod").write_text("module x\n")
            good = _v4(["rust"], [["uv", "sync"]])
            for manifest, effective in ((good, None), (None, _effective(good)),
                                        ({**good, "setup_steps": "uv sync"}, _effective(good)),
                                        ({**good, "dep_cache": {"bogus": 1}}, _effective(good))):
                facts = {**hd.warm_cache_facts(root, manifest, effective), "cow_clone": "supported"}
                self.assertEqual(set(facts) - {"cow_clone"}, set(hd.WARM_CACHE_FACT_KEYS))
                self.assertTrue(all(v is None for k, v in facts.items() if k != "cow_clone"), facts)
                self.assertEqual(hp.storage_advisories(facts), [])

    def test_facts_never_carry_paths_contents_or_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Cargo.toml").write_text("secret-cargo")
            (root / ".cargo").mkdir()
            (root / ".cargo" / "config.toml").write_text('[build]\nrustc-wrapper = "/opt/secret/sccache"\n')
            manifest = _v4(["rust"], [["uv", "sync", "--token=secret-arg"]])
            facts = hd.warm_cache_facts(root, manifest, _effective(manifest))
            text = json.dumps(facts)
            for leak in (tmp, "secret", "sccache\"", "uv sync", "--token"):
                self.assertNotIn(leak, text)
            self.assertTrue(all(v is None or type(v) in (bool, int, str, list) for v in facts.values()), facts)


def _rewrite(repo: Path, edit: Any, files: dict[str, str]) -> None:
    """Apply ``edit`` to the committed manifest, write ``files`` and commit everything."""
    path = repo / ".factonio" / "harness.json"
    manifest = json.loads(path.read_text())
    edit(manifest)
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    _commit_all(repo, "warm")


def _rust(manifest: dict[str, Any]) -> None:
    manifest.pop("toolkit", None)  # the initialized python repo's toolkit is invalid once stack is rust
    manifest.update(stack=["rust"], cache_env={}, regenerable_dirs=[],
                    setup_steps=[{"cwd": ".", "argv": ["cargo", "fetch"]}])


class TestHarnessCheckWarmCache(unittest.TestCase):
    def test_rust_check_reports_new_facts_and_codes_read_only_without_changing_the_verdict(self) -> None:
        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            _rewrite(repo, _rust, {"Cargo.toml": "[package]\nname = \"svc\"\n"})
            before = _tree(repo)
            with mock.patch.object(hd, "probe_cow", return_value="supported"):
                res = check_harness(str(repo))
            self.assertEqual((_tree(repo), _git(repo, "status", "--porcelain", "--ignored")), (before, ""))
            storage = res["storage"]
            self.assertEqual(set(storage), STORAGE_KEYS)
            self.assertEqual((storage["dep_cache_plan"], storage["cargo_target_dir"]), ("disabled", "shared"))
            self.assertEqual([c for c in storage["advisories"] if c in NEW_CODES], ["sccache_not_wired"])
            with mock.patch("factonio.harness.storage_diagnostics", return_value={}):
                bare = check_harness(str(repo))
            for key in ("ok", "valid", "errors", "warnings"):
                self.assertEqual(res[key], bare[key], key)
            self.assertEqual((res["ok"], res["valid"]), (True, True), res["errors"])
            run = harness_cli()
            with mock.patch.object(hd, "probe_cow", return_value="supported"):
                code, out, _ = run("harness", "check", str(repo), "--json")
                self.assertEqual(code, 0, out)
                self.assertIn("sccache_not_wired", json.loads(out)["storage"]["advisories"])
                code, out, _ = run("harness", "check", str(repo))
            self.assertEqual(code, 0, out)
            self.assertIn(f"  advisory: sccache_not_wired ({hp.STORAGE_ADVISORY_TEXT['sccache_not_wired']})",
                          out.splitlines())
            with mock.patch("factonio.harness.storage_diagnostics", return_value={}):
                self.assertEqual(run("harness", "check", str(repo), "--json")[0], 0)
            _rewrite(repo, lambda m: m.update(cache_env={"CARGO_TARGET_DIR": None}),
                     {".cargo/config.toml": '[build]\nrustc-wrapper = "sccache"\n'})
            storage = check_harness(str(repo))["storage"]
            self.assertEqual(storage["cargo_target_dir"], "unset")
            self.assertEqual([c for c in storage["advisories"] if c in NEW_CODES], ["cargo_target_dir_opt_in"])

    def test_text_mode_prints_every_new_code_with_its_text(self) -> None:
        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            off = {k: None for k in ("PIP_CACHE_DIR", "UV_CACHE_DIR", "MYPY_CACHE_DIR", "RUFF_CACHE_DIR")}
            _rewrite(repo, lambda m: m.update(stack=["python"], cache_env=off, setup_steps=[
                {"cwd": ".", "argv": ["uv", "sync", "--frozen"]}]), {"go.mod": "module svc\n"})
            with mock.patch.object(hd, "probe_cow", return_value="supported"):
                code, out, _ = harness_cli()("harness", "check", str(repo))
            self.assertEqual(code, 0, out)
            for code_ in ("setup_without_cache_env", "uv_cache_opt_in", "uv_link_mode_clone", "go_cache_opt_in"):
                self.assertIn(f"  advisory: {code_} ({hp.STORAGE_ADVISORY_TEXT[code_]})", out.splitlines())

    def test_an_invalid_manifest_emits_no_new_code_and_null_facts(self) -> None:
        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            invalid = ({"cache_env": {"CARGO_TARGET_DIR": "/abs/path"}}, {"unexpected_key": True})
            for i, extra in enumerate(invalid):
                _rewrite(repo, lambda m, extra=extra: (m.pop("unexpected_key", None), _rust(m), m.update(extra)),
                         {"Cargo.toml": ""})
                res = check_harness(str(repo))
                code, out, _ = harness_cli()("harness", "check", str(repo), "--json")
                for storage, valid in ((res["storage"], res["valid"]), (json.loads(out)["storage"], code == 0)):
                    with self.subTest(case=i):
                        self.assertFalse(valid)
                        self.assertEqual((storage["dep_cache_plan"], storage["cargo_target_dir"]), (None, None))
                        self.assertFalse(set(storage["advisories"]) & NEW_CODES, storage["advisories"])

    def test_an_invalid_manifest_keeps_the_legacy_cache_env_for_existing_codes(self) -> None:
        with _npm_repo() as (_home, repo):
            _rewrite(repo, lambda m: m.update(unexpected_key=True,
                                              cache_env={"PLAYWRIGHT_BROWSERS_PATH": "{cache_dir}/ms-playwright"}), {})
            res = check_harness(str(repo))
            storage = res["storage"]
            self.assertFalse(res["valid"])
            self.assertNotIn("playwright_browsers_cache_opt_in", storage["advisories"])
            self.assertIn("large_npm_repo_consider_pnpm_or_bun", storage["advisories"])
            self.assertEqual((storage["dep_cache_plan"], storage["cargo_target_dir"]), (None, None))
            self.assertFalse(set(storage["advisories"]) & NEW_CODES, storage["advisories"])

    def test_init_dry_run_never_reports_a_warm_cache_code(self) -> None:
        with isolated_hermes_home() as home:
            repo = home / "crate"
            repo.mkdir()
            _git(repo, "init", "-q")
            (repo / "Cargo.toml").write_text("[package]\nname = \"crate\"\nversion = \"0.1.0\"\n")
            (repo / "src").mkdir()
            (repo / "src" / "main.rs").write_text("fn main() {}\n")
            _commit_all(repo, "crate")
            before = _tree(repo)
            res = bootstrap_verify_harness(str(repo), dry_run=True)
            self.assertEqual((_tree(repo), res["storage_advisories"]), (before, []))
            self.assertFalse(hp.STATIC_STORAGE_ADVISORIES & NEW_CODES)


class TestStorageNeverBlocks(unittest.TestCase):
    def test_a_fifo_lockfile_never_stalls_the_check(self) -> None:
        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            os.mkfifo(repo / "package-lock.json")
            done = threading.Event()
            result: dict[str, Any] = {}

            def run() -> None:
                result.update(check_harness(str(repo)))
                done.set()

            threading.Thread(target=run, daemon=True).start()
            self.assertTrue(done.wait(60), "harness check blocked on a FIFO lockfile")
            self.assertIsNone(result["storage"]["js_lockfile_packages"])


if __name__ == "__main__":
    unittest.main()
