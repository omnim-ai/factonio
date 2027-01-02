"""Mechanical Verification's reusable `flock`-held checkout slots (`work_root.slot_run_dir` / `release_run_dir`):
slot reuse, exclusion, fail-closed wiping and never writing through unsafe slot components."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._harness_fixtures import start_approval_stub
from tests.test_mechanical_verify_setup_command import PY, _CloneCase, _leftovers, _no_root, _py, _setup_repo

setUpModule = start_approval_stub


_SLOT_RUN = ("import json, os, sys; wt = os.getcwd(); slot = os.path.dirname(wt); out, victim = sys.argv[1:3]; "
             "json.dump({'slot': slot, 'entries': sorted(os.listdir(slot)), 'mode': os.stat(slot).st_mode & 0o777}, "
             "open(out, 'a')); open(out, 'a').write('\\n'); "
             "open(os.path.join(slot, 'planted.txt'), 'w').write('x'); "
             "os.symlink(victim, os.path.join(slot, 'escape')); ro = os.path.join(slot, 'ro'); os.mkdir(ro); "
             "open(os.path.join(ro, 'f'), 'w').write('x'); os.chmod(ro, 0o500); os.chmod(os.path.join(wt, '.git'), 0o500); "
             "os.chmod(slot, 0o755); sys.exit(4 if os.path.exists(out + '.fail') else 0)")


def _fd_snapshot() -> dict[str, str]:
    """``{fd: target}`` of every live descriptor (`os.readlink`); vanished entries (the enumeration fd) are skipped."""
    out: dict[str, str] = {}
    if os.path.isdir("/proc/self/fd"):
        for fd in os.listdir("/proc/self/fd"):
            try:
                out[fd] = os.readlink(f"/proc/self/fd/{fd}")
            except OSError:
                continue
    return out


_DIR_FLOCK_PROBE = ("import fcntl, os, sys; fd = os.open(sys.argv[1], os.O_RDONLY | os.O_DIRECTORY)\n"
                    "try: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB); print('free')\n"
                    "except BlockingIOError: print('busy')")


class TestMvCheckoutSlots(_CloneCase):
    """Mechanical Verification reuses a `flock`-held `work/mv-slots/<key16>/slot-<n>/` slot, emptied before checkout
    and before its lock is released; unusable slot components are never written through."""

    def setUp(self) -> None:
        super().setUp()
        from factonio.harness import work_root
        from factonio.harness.mechanical_checks import remove_temp_dir

        self.wr, self.remove = work_root, remove_temp_dir
        self.key_dir = self.work / "mv-slots" / work_root.slot_key_name("repo:demo")
        self.victim = self.home / "victim"
        self.victim.mkdir()
        (self.victim / "keep.txt").write_text("keep", encoding="utf-8")
        self.fds = _fd_snapshot()

    def _assert_no_fd_leak(self) -> None:
        if self.fds:
            now = _fd_snapshot()
            self.assertEqual({fd: t for fd, t in now.items() if self.fds.get(fd) != t}, {}, "no leaked fd")

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "needs /proc/self/fd")
    def test_the_fd_leak_check_catches_a_leaked_directory_fd(self):
        fd = os.open(self.home, os.O_RDONLY | os.O_DIRECTORY)  # typically reuses the enumeration fd's number
        try:
            with self.assertRaises(AssertionError):
                self._assert_no_fd_leak()
        finally:
            os.close(fd)
        self._assert_no_fd_leak()

    def _slot(self) -> Any:
        return self.wr.slot_run_dir("mv", "repo:demo", self.remove)

    def test_sequential_runs_reuse_slot_0_and_nothing_survives_pass_or_fail(self):
        marker = self.home / "slot.jsonl"
        repo, head = _setup_repo(self.home / "seq", setup=[PY, "-c", _SLOT_RUN, str(marker), str(self.victim)])
        statuses = []
        for fail in (False, True, False):
            Path(f"{marker}.fail").unlink(missing_ok=True)
            if fail:
                Path(f"{marker}.fail").write_text("", encoding="utf-8")
            statuses.append(self._phase(repo, head)["setup"]["status"])
        self.assertEqual(statuses, ["pass", "fail", "pass"])
        runs = [json.loads(line) for line in marker.read_text(encoding="utf-8").splitlines()]
        self.assertEqual({Path(r["slot"]).relative_to(os.path.realpath(self.work)).parts[::2] for r in runs},
                         {("mv-slots", "slot-0")}, "every sequential run reuses slot-0")
        self.assertEqual([(r["entries"], r["mode"]) for r in runs], [(["wt"], 0o700)] * 3, "empty, private slot")
        self.assertEqual([p.name for p in self.victim.iterdir()], ["keep.txt"])
        self._assert_no_fd_leak()

    def test_a_held_slot_is_skipped_and_all_busy_falls_back_to_a_private_run_dir(self):
        held = [self._slot() for _ in range(8)]
        self.assertEqual([(r.path, r.slot, r.root_kind) for r in held],
                         [(self.key_dir / f"slot-{n}", True, "work") for n in range(8)])
        extra = self._slot()
        self.assertEqual((extra.slot, extra.root_kind, extra.path.parent), (False, "work", self.work))
        self.assertTrue(extra.path.name.startswith(f"mv-{os.getpid()}-"))
        self.assertTrue(self.wr.release_run_dir(extra, self.remove))
        (held[3].path / "left.txt").write_text("x", encoding="utf-8")
        self.assertTrue(self.wr.release_run_dir(held[3], self.remove))
        again = self._slot()
        self.assertEqual(again.path, held[3].path)
        self.assertEqual(list(again.path.iterdir()), [])
        for run in (again, *held[:3], *held[4:]):
            self.assertTrue(self.wr.release_run_dir(run, self.remove))
        self.assertEqual(_leftovers(self.work), [])
        self._assert_no_fd_leak()

    def test_a_dirty_slot_is_emptied_before_use_without_following_symlinks(self):
        first = self._slot()
        self.assertTrue(self.wr.release_run_dir(first, self.remove))
        slot = first.path
        (slot / "wt" / ".git").mkdir(parents=True)
        (slot / "wt" / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        (slot / "wt").chmod(0o500)
        (slot / "escape").symlink_to(self.victim, target_is_directory=True)
        (slot / "file.lnk").symlink_to(self.victim / "keep.txt")
        slot.chmod(0o500)  # a crashed run's owner-only permission change
        run = self._slot()
        try:
            self.assertEqual((run.path, list(run.path.iterdir())), (slot, []))
            self.assertEqual(stat.S_IMODE(slot.lstat().st_mode), 0o700)
        finally:
            self.assertTrue(self.wr.release_run_dir(run, self.remove))
        self.assertEqual((self.victim / "keep.txt").read_text(encoding="utf-8"), "keep")
        self._assert_no_fd_leak()

    def _unsafe_slot_cases(self) -> dict[str, tuple[Any, str]]:
        outside = self.home / "outside"
        kd = self.key_dir

        def link(path: Path, target: Path) -> Any:
            return lambda: path.symlink_to(target, target_is_directory=target.is_dir())

        def chmod(path: Path, bits: int) -> Any:
            return lambda: path.chmod(bits)

        def write(path: Path) -> Any:
            return lambda: (shutil.rmtree(path), path.write_text("x", encoding="utf-8"))

        return {"symlinked mv-slots/": (lambda: (shutil.rmtree(kd.parent), link(kd.parent, outside)()), "private"),
                "mv-slots/ 0755": (chmod(kd.parent, 0o755), "private"),
                "symlinked key dir": (lambda: (shutil.rmtree(kd), link(kd, outside)()), "private"),
                "key dir 0750": (chmod(kd, 0o750), "private"), "key dir is a file": (write(kd), "private"),
                "symlinked slot-0": (lambda: (shutil.rmtree(kd / "slot-0"), link(kd / "slot-0", outside)()), "slot-1"),
                "slot-0 0701": (chmod(kd / "slot-0", 0o701), "slot-1"),
                "slot-0 is a file": (write(kd / "slot-0"), "slot-1"),
                "symlinked slot-0.lock": (lambda: ((kd / "slot-0.lock").unlink(),
                                                   link(kd / "slot-0.lock", outside / "f")()), "slot-1"),
                "slot-0.lock 0644": (chmod(kd / "slot-0.lock", 0o644), "slot-1")}

    @_no_root
    def test_unsafe_slot_components_are_never_written_through(self):
        outside = self.home / "outside"
        for label, (make, want) in self._unsafe_slot_cases().items():
            with self.subTest(label):
                shutil.rmtree(self.work, ignore_errors=True)
                shutil.rmtree(outside, ignore_errors=True)
                outside.mkdir(mode=0o700)
                (outside / "f").write_text("keep", encoding="utf-8")
                self.assertTrue(self.wr.release_run_dir(self._slot(), self.remove))
                make()
                run = self._slot()
                try:
                    got = run.path.name if run.slot else ("private" if run.path.parent == self.work else run.path)
                    self.assertEqual((got, run.root_kind), (want, "work"))
                finally:
                    self.assertTrue(self.wr.release_run_dir(run, self.remove))
                self.assertEqual(sorted(p.name for p in outside.iterdir()), ["f"])
                self.assertEqual((outside / "f").read_text(encoding="utf-8"), "keep")
        self._assert_no_fd_leak()

    def test_unwipeable_slot_and_foreign_owner_are_skipped(self):
        self.assertTrue(self.wr.release_run_dir(self._slot(), self.remove))
        (self.key_dir / "slot-0" / "stuck").write_text("x", encoding="utf-8")
        real_unlink = os.unlink

        def unlink(name: Any, *args: Any, **kwargs: Any) -> None:
            if name == "stuck":
                raise PermissionError(name)
            real_unlink(name, *args, **kwargs)

        with mock.patch.object(self.wr.os, "unlink", side_effect=unlink):
            stubborn = self._slot()
        self.assertEqual(stubborn.path.name, "slot-1")
        self.assertTrue(self.wr.release_run_dir(stubborn, self.remove))
        with mock.patch.object(self.wr.os, "getuid", return_value=os.getuid() + 1):
            foreign = self._slot()
        self.assertEqual((foreign.slot, foreign.root_kind), (False, "temp_fallback"))
        self.assertTrue(self.wr.release_run_dir(foreign, self.remove))
        self.assertTrue((self.key_dir / "slot-0" / "stuck").exists(), "nothing written through")
        self._assert_no_fd_leak()

    def test_a_tampered_slot_fails_release_but_frees_its_lock(self):
        import fcntl

        run = self._slot()
        shutil.rmtree(run.path)
        run.path.symlink_to(self.victim, target_is_directory=True)
        self.assertFalse(self.wr.release_run_dir(run, self.remove))
        self.assertEqual((self.victim / "keep.txt").read_text(encoding="utf-8"), "keep")
        probe = os.open(self.key_dir / "slot-0.lock", os.O_RDONLY)
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the lock was released
        finally:
            os.close(probe)
        self._assert_no_fd_leak()

    def _outside_slot(self, label: str, tag: str) -> tuple[Path, Path]:
        """``(replaced component, outside slot-0)``: a directory ``outside-<tag>`` laid out like the ``label``
        ancestor (``mv-slots`` or ``key dir``), holding ``slot-0/keep.txt`` with non-default modes."""
        replaced = self.key_dir.parent if label == "mv-slots" else self.key_dir
        outside = self.home / f"outside-{tag}"
        slot = outside / self.key_dir.name / "slot-0" if label == "mv-slots" else outside / "slot-0"
        slot.mkdir(parents=True)
        (slot / "keep.txt").write_text("keep", encoding="utf-8")
        (slot / "keep.txt").chmod(0o640)
        slot.chmod(0o750)
        return replaced, slot

    @_no_root
    def test_a_replaced_slot_ancestor_fails_release_and_touches_nothing_outside(self):
        for label, swap in (("key dir", "symlink"), ("mv-slots", "symlink"), ("key dir", "real dir")):
            with self.subTest(label=label, swap=swap):
                shutil.rmtree(self.work, ignore_errors=True)
                replaced, outside = self._outside_slot(label, f"{label}-{swap}".replace(" ", "-"))
                run = self._slot()
                (run.path / "wt").mkdir()
                replaced.rename(replaced.with_name(replaced.name + ".moved"))
                if swap == "symlink":
                    replaced.symlink_to(outside.parent if label == "key dir" else outside.parent.parent,
                                        target_is_directory=True)
                else:
                    shutil.copytree(outside.parent, replaced)
                    outside = replaced / "slot-0"
                self.assertFalse(self.wr.release_run_dir(run, self.remove))
                self.assertEqual(((outside / "keep.txt").read_text(encoding="utf-8"),
                                  stat.S_IMODE(outside.lstat().st_mode),
                                  stat.S_IMODE((outside / "keep.txt").lstat().st_mode)), ("keep", 0o750, 0o640))
                self._assert_no_fd_leak()

    def _wedging_cases(self) -> tuple[int, ...]:
        return 0o000, 0o100, 0o200, 0o300

    @_no_root
    def test_a_crashed_slot_with_owner_bits_cleared_is_reclaimed_clean(self):
        o_paths = (getattr(os, "O_PATH", 0), 0)  # 0: the lstat + chmod(follow_symlinks=False) fallback (macOS)
        for mode, o_path in ((m, o) for m in self._wedging_cases() for o in dict.fromkeys(o_paths)):
            with self.subTest(mode=oct(mode), o_path=o_path), mock.patch.object(self.wr.os, "O_PATH", o_path,
                                                                                create=True):
                shutil.rmtree(self.work, ignore_errors=True)
                crashed = self._slot()
                slot = crashed.path
                (slot / "wt" / "deep").mkdir(parents=True)
                (slot / "wt" / "deep" / "f").write_text("x", encoding="utf-8")
                (slot / "wt" / "deep").chmod(mode)
                (slot / "wt").chmod(mode)
                slot.chmod(mode)
                assert crashed.owner_lock_fd is not None and crashed.slot_lock_fd is not None
                os.close(crashed.owner_lock_fd)  # the owner died without releasing its slot
                os.close(crashed.slot_lock_fd)
                run = self._slot()
                try:
                    self.assertEqual((run.path, list(run.path.iterdir()), stat.S_IMODE(slot.lstat().st_mode)),
                                     (slot, [], 0o700))
                finally:
                    self.assertTrue(self.wr.release_run_dir(run, self.remove))
                self._assert_no_fd_leak()

    @_no_root
    def test_a_run_that_clears_the_slot_owner_bits_is_still_wiped(self):
        for mode in self._wedging_cases():
            with self.subTest(mode=oct(mode)):
                repo, head = _setup_repo(self.home / f"wedge-{mode:o}", setup=_py(
                    "import os; os.mkdir('../junk'); os.mkdir('../junk/d'); os.chmod('../junk/d', 0o000); "
                    f"os.chmod(os.path.dirname(os.getcwd()), {mode})"))
                res = self._phase(repo, head)
                self.assertNotIn("Mechanical Verification worktree cleanup failed.", res["public_errors"])
                if mode & 0o100:  # still traversable: the run passes; else it fails closed, cleanup still succeeds
                    self._assert_pass(res)
                else:
                    self.assertEqual(res["mechanical_checks"]["status"], "fail")
                slots = list((self.work / "mv-slots").iterdir())[0]
                self.assertEqual((list((slots / "slot-0").iterdir()), stat.S_IMODE((slots / "slot-0").lstat().st_mode)),
                                 ([], 0o700))

    def test_a_bare_slot_name_in_hook_output_is_not_scrubbed(self):
        repo, head = _setup_repo(self.home / "slotname", hooks=[{"name": "names", "kind": "static_check", "command": _py(
            "import os, sys; print(os.getcwd(), 'AssertionError: expected slot-0, got slot-1'); sys.exit(1)")}])
        res = self._phase(repo, head)
        hook = next(h for h in res["hook_results"] if h["name"] == "names")
        for text in (hook["output_excerpt"], json.dumps(res["public_errors"])):
            self.assertIn(str(self.work / "mv-slots"), text)
            self.assertIn("/slot-0/wt AssertionError: expected slot-0, got slot-1", text)

    def test_a_stale_private_run_dir_is_swept_when_a_slot_is_used(self):
        kept = self._slot()
        self.assertTrue(self.wr.release_run_dir(kept, self.remove))
        stale = self.work / "mv-1-abandoned"
        (stale / "wt").mkdir(parents=True)
        Path(f"{stale}.lock").write_text("", encoding="utf-8")
        before = sorted(p.name for p in self.key_dir.iterdir())
        run = self._slot()
        try:
            self.assertEqual((run.slot, run.path), (True, kept.path))
            self.assertFalse(os.path.lexists(stale) or os.path.lexists(f"{stale}.lock"))
            self.assertEqual(sorted(p.name for p in self.key_dir.iterdir()), before)
        finally:
            self.assertTrue(self.wr.release_run_dir(run, self.remove))
        self._assert_no_fd_leak()

    def _dir_flock_from_another_process(self, path: Path) -> str:
        return subprocess.run([PY, "-c", _DIR_FLOCK_PROBE, str(path)], capture_output=True, text=True,
                              check=True).stdout.strip()

    def test_a_replaced_slot_lock_file_never_hands_out_a_live_slot_twice(self):
        first = self._slot()
        self.assertEqual(self._dir_flock_from_another_process(first.path), "busy", "slot dir flock held")
        (first.path / "a.txt").write_text("a", encoding="utf-8")
        (self.key_dir / "slot-0.lock").unlink()  # a hook removes the held slot's lock file
        second = self._slot()
        try:
            self.assertEqual(second.path.name, "slot-1")
            self.assertTrue((first.path / "a.txt").exists(), "the first run's checkout survives the second acquire")
            (second.path / "b.txt").write_text("b", encoding="utf-8")
        finally:
            self.assertTrue(self.wr.release_run_dir(first, self.remove))
        self.assertEqual(self._dir_flock_from_another_process(first.path), "free")
        self.assertEqual([p.name for p in second.path.iterdir()], ["b.txt"], "release touches only its own slot")
        self.assertTrue(self.wr.release_run_dir(second, self.remove))
        again = self._slot()
        self.assertEqual(again.path.name, "slot-0")
        self.assertTrue(self.wr.release_run_dir(again, self.remove))
        self._assert_no_fd_leak()

    def _wipe_then_write(self, path: Path) -> Any:
        """`_wipe_at` that lets a concurrent writer create ``path`` right after the top-level wipe."""
        real, calls = self.wr._wipe_at, []

        def wipe(fd: int) -> None:
            top = not calls
            calls.append(fd)
            real(fd)
            if top:
                path.write_text("late", encoding="utf-8")
        return mock.patch.object(self.wr, "_wipe_at", side_effect=wipe)

    def test_an_entry_created_during_the_wipe_fails_closed(self):
        run = self._slot()
        (run.path / "wt").mkdir()
        with self._wipe_then_write(run.path / "late.txt"):
            self.assertFalse(self.wr.release_run_dir(run, self.remove))
        self.assertEqual([p.name for p in run.path.iterdir()], ["late.txt"])
        with self._wipe_then_write(run.path / "late2.txt"):
            nxt = self._slot()
        try:
            self.assertEqual(nxt.path.name, "slot-1", "a slot written during its wipe is skipped")
            self.assertEqual(list(nxt.path.iterdir()), [])
        finally:
            self.assertTrue(self.wr.release_run_dir(nxt, self.remove))
        self._assert_no_fd_leak()

    @_no_root
    def test_a_read_only_key_dir_is_not_allocated_but_a_held_slot_still_releases(self):
        self.addCleanup(lambda: self.key_dir.exists() and self.key_dir.chmod(0o700))
        held = self._slot()
        self.assertTrue(self.wr.release_run_dir(self._slot(), self.remove))  # slot-1 and its lock file exist
        (held.path / "wt").mkdir()
        self.key_dir.chmod(0o500)
        other = self._slot()
        try:
            self.assertEqual((other.slot, other.root_kind, other.path.parent), (False, "work", self.work))
        finally:
            self.assertTrue(self.wr.release_run_dir(other, self.remove))
        self.assertTrue(self.wr.release_run_dir(held, self.remove))
        self.assertEqual(list(held.path.iterdir()), [])
        self.assertEqual(sorted(p.name for p in self.key_dir.iterdir()), ["slot-0", "slot-0.lock", "slot-1",
                                                                          "slot-1.lock"])
        self._assert_no_fd_leak()

    def test_a_key_dir_pruned_before_its_slot_lock_is_never_used(self):
        real, trash = self.wr._open_chain, self.work / ".trash-pruned"

        def pruned_meanwhile(*args: Any, **kw: Any) -> Any:  # `cache prune` renames the key dir after it opened
            out = real(*args, **kw)
            if kw.get("create") and not trash.exists():
                self.key_dir.rename(trash)
            return out

        with mock.patch.object(self.wr, "_open_chain", side_effect=pruned_meanwhile):
            run = self._slot()
        try:
            self.assertEqual((run.slot, run.path.parent), (False, self.work))
            self.assertEqual([n for n in os.listdir(trash) if not n.endswith(".lock")], [])
        finally:
            self.assertTrue(self.wr.release_run_dir(run, self.remove))
        self._assert_no_fd_leak()

    def test_sweep_never_touches_mv_slots(self):
        run = self._slot()
        self.assertTrue(self.wr.release_run_dir(run, self.remove))
        (run.path / "busy").write_text("x", encoding="utf-8")
        self.assertEqual(self.wr.sweep_stale(self.work, self.remove), [])
        self.assertTrue((run.path / "busy").exists())
        self.assertEqual(sorted(p.name for p in self.key_dir.iterdir())[:2], ["slot-0", "slot-0.lock"])
