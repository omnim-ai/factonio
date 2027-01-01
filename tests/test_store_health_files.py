"""`store_health`'s file checks on both stores: links, special files and access failures of a store or an existing
sidecar fail closed without opening, repairing or re-permissioning anything; absent sidecars stay healthy."""

from __future__ import annotations

import contextlib
import errno
import itertools
import os
import shutil
import sqlite3
import unittest
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from tests._env import isolated_hermes_home


def _no_raw_open() -> contextlib.ExitStack:
    """Fail the test if validation opens any file outside SQLite: closing such a descriptor drops SQLite's locks."""
    stack = contextlib.ExitStack()
    from factonio import ledger
    import io
    marker, original, wrap = ledger.ledger_path().with_suffix(".lock"), os.open, io.open
    locks: set[int] = set()

    def guarded(path: Any, *args: Any, **kw: Any) -> int:
        if Path(path) != marker:
            raise AssertionError(f"raw open during validation: {path}")
        fd = original(path, *args, **kw)
        locks.add(fd)
        return fd

    def fdopen(fd: Any, *args: Any, **kw: Any) -> Any:
        if fd not in locks:
            raise AssertionError(f"io.open during validation: {fd}")
        locks.remove(fd)
        return wrap(fd, *args, **kw)

    stack.enter_context(mock.patch("os.open", guarded))
    stack.enter_context(mock.patch("io.open", fdopen))
    stack.enter_context(mock.patch("builtins.open", side_effect=AssertionError("raw open during validation")))
    return stack


@contextlib.contextmanager
def _removed(p: Path) -> Iterator[None]:
    """Whatever a case puts at ``p`` (absent before) is removed afterwards."""
    assert not os.path.lexists(p)
    try:
        yield
    finally:
        if p.is_dir() and not p.is_symlink():
            p.rmdir()
        elif os.path.lexists(p):
            real = p.resolve() if p.is_symlink() else None
            p.unlink()
            if real is not None and real.name.endswith(".real"):
                real.unlink(missing_ok=True)


@contextlib.contextmanager
def _replaced(p: Path) -> Iterator[None]:
    """``p`` moved to ``<p>.saved`` for the case, then put back."""
    saved = Path(f"{p}.saved")
    shutil.move(p, saved)
    try:
        with _removed(p):
            yield
    finally:
        shutil.move(saved, p)


@contextlib.contextmanager
def _reinspection_fails(sidecar: Path, failure: int) -> Iterator[None]:
    """``sidecar`` exists but fails its access check, and every later ``lstat`` of it fails with ``failure``."""
    real_lstat, real_access, seen = os.lstat, os.access, [0]

    def inspect(p: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if Path(p) == sidecar:
            seen[0] += 1
            if seen[0] > 1:
                raise (FileNotFoundError if failure == errno.ENOENT else OSError)(failure, os.strerror(failure))
        return real_lstat(p, *args, **kwargs)

    def access(p: Any, mode: int, *args: Any, **kwargs: Any) -> bool:
        return False if Path(p) == sidecar else real_access(p, mode, *args, **kwargs)

    with mock.patch("os.lstat", side_effect=inspect), mock.patch("os.access", side_effect=access):
        yield


def _fifo(p: Path) -> None:
    os.mkfifo(p)


def _directory(p: Path) -> None:
    p.mkdir()


def _link_to_copy(p: Path) -> None:
    real = p.with_name(p.name + ".real")
    real.write_bytes(b"")
    p.symlink_to(real)


def _dangling(p: Path) -> None:
    p.symlink_to(p.with_name("nowhere"))


def _read_only(p: Path) -> None:
    p.write_bytes(b"")
    p.chmod(0o444)


class TestStoreHealthFiles(unittest.TestCase):
    @contextlib.contextmanager
    def _stores(self) -> Iterator[dict[str, tuple[Path, Callable[[], Optional[str]]]]]:
        from factonio import ledger
        from factonio.foundation.store_kanban import BoardUnavailable, board_health

        def check_ledger(probe: bool = False) -> Optional[str]:
            try:
                if probe:
                    with ledger.held_history("factory"):
                        pass
                else:
                    ledger.store.require_ready()
            except ledger.LedgerUnavailable as exc:
                return str(exc)
            return None

        def board() -> Optional[str]:
            try:
                board_health(home / "kanban.db")
            except BoardUnavailable as exc:
                return str(exc)
            return None

        with isolated_hermes_home(stores=True) as home, \
                mock.patch.dict(os.environ, {"HERMES_KANBAN_BUSY_TIMEOUT_MS": "100"}), \
                mock.patch.object(ledger.store, "_WAIT", 0.1):
            path = ledger.ledger_path()
            # The first-use Card check reads the board read-only. Let SQLite retire its idle WAL.
            with contextlib.closing(sqlite3.connect(home / "kanban.db")) as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            yield {"kanban.db": (home / "kanban.db", board),
                   "ledger.db": (path, check_ledger),
                   "ledger.db+probe": (path, lambda: check_ledger(True))}

    def _snapshot(self, path: Path) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for entry in path.parent.iterdir():
            if entry.name.startswith(path.name):
                st = os.lstat(entry)
                body = entry.read_bytes() if entry.is_file() and not entry.is_symlink() else None
                out[entry.name] = (st.st_mode, st.st_ino, body)
        return out

    def test_healthy_idle_stores_without_sidecars_pass_without_raw_opens(self) -> None:
        with self._stores() as stores:
            for name, (path, check) in stores.items():
                with self.subTest(store=name):
                    for end in ("-wal", "-shm", "-journal"):
                        self.assertFalse(os.path.lexists(f"{path}{end}"))
                    with _no_raw_open():
                        self.assertIsNone(check())

    def test_a_live_writer_s_sidecars_pass_and_keep_their_identity(self) -> None:
        with self._stores() as stores:
            for name, (path, check) in stores.items():
                with self.subTest(store=name), contextlib.closing(sqlite3.connect(path)) as writer:
                    writer.execute("PRAGMA journal_mode=WAL")
                    writer.execute("BEGIN IMMEDIATE")
                    writer.execute("CREATE TABLE probe(x)")
                    writer.execute("INSERT INTO probe VALUES (1)")
                    shm = os.stat(f"{path}-shm")
                    with _no_raw_open():
                        problem = check()
                    # the board's own write probe finds the live writer's lock: busy, never healthy
                    if name in ("kanban.db", "ledger.db+probe"):
                        self.assertIsNotNone(problem)
                    else:
                        self.assertIsNone(problem)
                    now = os.stat(f"{path}-shm")
                    self.assertTrue(os.path.samestat(shm, now))
                    self.assertEqual(now.st_size, shm.st_size)
                    self.assertTrue(writer.in_transaction)
                    writer.rollback()

    def test_a_linked_or_special_store_file_is_refused_unchanged(self) -> None:
        cases = ((_link_to_copy, "is a symlink"), (_dangling, "is a symlink"),
                 (_fifo, "is not a regular file"), (_directory, "is not a regular file"))
        with self._stores() as stores:
            for (name, (path, check)), (make, why) in itertools.product(stores.items(), cases):
                with self.subTest(store=name, make=make.__name__), _replaced(path):
                    make(path)
                    if make is _link_to_copy:
                        shutil.copy(f"{path}.saved", path.resolve())
                    before = self._snapshot(path)
                    with _no_raw_open():
                        problem = check()
                    self.assertIn(f"{path.name} {why}", str(problem))
                    self.assertEqual(self._snapshot(path), before)

    def test_an_existing_linked_special_or_read_only_sidecar_is_refused_unchanged(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root ignores file permissions")
        cases = ((_link_to_copy, "is a symlink"), (_dangling, "is a symlink"), (_fifo, "is not a regular file"),
                 (_directory, "is not a regular file"), (_read_only, "is not readable and writable"))
        with self._stores() as stores:
            for (name, (path, check)), end, (make, why) in itertools.product(
                    stores.items(), ("-wal", "-shm", "-journal"), cases):
                sidecar = Path(f"{path}{end}")
                with self.subTest(store=name, sidecar=end, make=make.__name__), _removed(sidecar):
                    make(sidecar)
                    before = self._snapshot(path)
                    with _no_raw_open():
                        problem = check()
                    self.assertIn(f"{sidecar.name} {why}", str(problem))
                    self.assertEqual(self._snapshot(path), before)

    def test_a_sidecar_whose_reinspection_fails_is_refused_and_only_a_confirmed_removal_counts_as_absent(self) -> None:
        with self._stores() as stores:
            for (name, (path, check)), end, failure in itertools.product(
                    stores.items(), ("-wal", "-shm", "-journal"), (errno.EACCES, errno.EIO, errno.ENOENT)):
                sidecar = Path(f"{path}{end}")
                with self.subTest(store=name, sidecar=end, failure=errno.errorcode[failure]), _removed(sidecar):
                    sidecar.write_bytes(b"")
                    before = self._snapshot(path)
                    with _no_raw_open(), _reinspection_fails(sidecar, failure):
                        problem = check()
                    if failure != errno.ENOENT:
                        self.assertIn(f"unreadable ({os.strerror(failure)})", str(problem))
                        self.assertEqual(self._snapshot(path), before)
                        continue
                    self.assertIsNone(problem)  # SQLite then owns the sidecars: it may remove or recreate them
                    for extra in set(self._snapshot(path)) - set(before):
                        (path.parent / extra).unlink()

    def test_unreadable_unwritable_store_or_directory_is_refused_and_keeps_its_permissions(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root ignores file permissions")
        with self._stores() as stores:
            for (name, (path, check)), (target, mode) in itertools.product(
                    stores.items(), (("file", 0o444), ("file", 0o200), ("dir", 0o500))):
                item = path if target == "file" else path.parent
                with self.subTest(store=name, target=target, mode=oct(mode)):
                    old = item.stat().st_mode & 0o777
                    item.chmod(mode)
                    try:
                        with _no_raw_open():
                            problem = check()
                        self.assertIn("is not readable and writable", str(problem))
                        self.assertEqual(item.stat().st_mode & 0o777, mode)
                    finally:
                        item.chmod(old)

    def test_a_missing_or_empty_store_is_still_refused(self) -> None:
        with self._stores() as stores:
            for name, (path, check) in stores.items():
                with self.subTest(store=name):
                    saved = path.read_bytes()
                    path.write_bytes(b"")
                    with _no_raw_open():
                        self.assertIn("uninitialized" if name == "kanban.db" else "ledger is empty", str(check()))
                    path.unlink()
                    with _no_raw_open():
                        self.assertIn("missing", str(check()))
                    self.assertFalse(os.path.lexists(path))
                    path.write_bytes(saved)
                    path.chmod(0o600)


class TestNamedStatusOnALinkedSidecar(unittest.TestCase):
    def test_status_reports_unknown_naming_the_store_and_repairs_nothing(self) -> None:
        from factonio import ledger
        from tests.test_workstream_pause import WS
        from tests.test_workstream_pause_stores import _cli, _workstream

        for store in ("kanban.db", "ledger.db"):
            with self.subTest(store=store), _workstream() as ctx:
                path = ctx["home"] / "kanban.db" if store == "kanban.db" else ledger.ledger_path()
                self.assertEqual(_cli("status", "--workstream", WS)["paused"], False)
                sidecar = Path(f"{path}-journal")
                _link_to_copy(sidecar)
                status = _cli("status", "--workstream", WS)
                self.assertEqual((status["rc"], status["paused"]), (0, None), status)
                self.assertIn(f"{store} is unreadable ({sidecar.name} is a symlink", status["pause_error"])
                self.assertTrue(sidecar.is_symlink())


if __name__ == "__main__":
    unittest.main()
