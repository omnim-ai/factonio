"""The private stores of publish previews: one JSON record per Unit under
`<root HERMES_HOME>/plugin-data/factonio/previews/` and one per ended attempt under `preview-ends/` beside it (``0700``,
files ``0600``, never through a symlink), so a fault of either leaves the other usable.

This module owns persistence only. What a record means, and which change is allowed, is decided by the Pure Core
`verification.preview`, whose codecs the caller passes in: this layer cannot import it. A record is named
by a digest of its key, replaced atomically under one `flock` and read without it. Anything unexpected is
`PreviewStoreUnavailable`, never an empty store.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, Callable, Generic, Iterator, NoReturn, Optional, Protocol, TypeVar

from ..foundation.store_kanban import get_root_hermes_home_path
from ..foundation.validators import no_duplicate_keys
from ..foundation.vocabulary import PLUGIN_ID

Key = tuple[str, ...]  # registered Repository, Workstream, stable Unit identity, and what else names the record

MAX_RECORD_BYTES = 4 * 1024 * 1024
_RECORD_RE = re.compile(r"[0-9a-f]{64}\.json")
_TMP_PREFIX = ".tmp-"
_FLAGS = os.O_NOFOLLOW | os.O_CLOEXEC


class PreviewStoreUnavailable(Exception):
    """The store cannot be read or written safely. The text is fixed: it names no path and no content. After a failed
    write the change may still have landed, so read the record again before acting on it."""

    def __init__(self) -> None:
        super().__init__("The preview store is unavailable.")


class Record(Protocol):
    @property
    def key(self) -> Key: ...

    @property
    def generation(self) -> int: ...


R = TypeVar("R", bound=Record)


def new_preview_id() -> str:
    return secrets.token_hex(16)


def previews_dir(folder: str = "previews") -> Path:
    """The store directory (never created by a read)."""
    return get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / folder


def _record_name(key: Key) -> str:
    return hashlib.sha256(json.dumps(key).encode("ascii")).hexdigest() + ".json"


def _require_private(fd: int, is_kind: Callable[[int], bool]) -> None:
    info = os.fstat(fd)
    if not is_kind(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise OSError("not a private entry of this user")
    # A record replaced while it is read has no link left; only a second name is foreign.
    if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
        raise OSError("more than one link")


@contextmanager
def _directory(path: Path, *, create: bool) -> Iterator[Optional[int]]:
    """A descriptor of the verified store directory; ``None`` when it does not exist."""
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
        with suppress(FileExistsError):
            os.mkdir(path, 0o700)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | _FLAGS)
    except FileNotFoundError:
        yield None
        return
    try:
        _require_private(fd, stat.S_ISDIR)
        yield fd
    finally:
        os.close(fd)


def _reject_constant(_: str) -> NoReturn:
    raise ValueError("non-finite number")


def _load(directory: int, name: str) -> Any:
    """The JSON value of one record, ``None`` when it does not exist."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | _FLAGS, dir_fd=directory)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as fh:
        _require_private(fd, stat.S_ISREG)
        data = fh.read(MAX_RECORD_BYTES + 1)
    if len(data) > MAX_RECORD_BYTES:
        raise ValueError("record too large")
    value = json.loads(data.decode("utf-8"), object_pairs_hook=no_duplicate_keys, parse_constant=_reject_constant)
    if value is None:
        raise ValueError("record is null")
    return value


def _replace(directory: int, name: str, payload: bytes) -> None:
    tmp = _TMP_PREFIX + secrets.token_hex(8)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _FLAGS, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fd)
        os.replace(tmp, name, src_dir_fd=directory, dst_dir_fd=directory)
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp, dir_fd=directory)
        raise
    os.fsync(directory)


def _drop_stale_tmp(directory: int) -> None:
    """Remove what a writer that died left behind: under the lock no other writer has a temporary file."""
    for name in os.listdir(directory):
        if name.startswith(_TMP_PREFIX):
            os.unlink(name, dir_fd=directory)


@contextmanager
def _locked(directory: int) -> Iterator[None]:
    fd = os.open(".lock", os.O_RDWR | os.O_CREAT | os.O_NONBLOCK | _FLAGS, 0o600, dir_fd=directory)
    try:
        _require_private(fd, stat.S_ISREG)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing the only descriptor releases the flock


class _ChangeFailed(Exception):
    """Carries an exception of the caller's ``change`` past the store's own error handling."""


@contextmanager
def _fail_closed() -> Iterator[None]:
    try:
        yield
    except _ChangeFailed as exc:
        assert exc.__cause__ is not None
        raise exc.__cause__ from None
    except (OSError, ValueError, RecursionError):
        raise PreviewStoreUnavailable() from None


class PreviewStore(Generic[R]):
    """Records of one type in ``folder``, given its strict codec (``decode`` raises ``ValueError`` for anything malformed)."""

    def __init__(self, decode: Callable[[Any], R], encode: Callable[[R], dict[str, Any]], folder: str = "previews") -> None:
        self._decode, self._encode, self._folder = decode, encode, folder

    def _read(self, directory: int, name: str) -> Optional[R]:
        raw = _load(directory, name)
        if raw is None:
            return None
        record = self._decode(raw)
        if _record_name(record.key) != name:
            raise ValueError("record belongs to another key")
        return record

    def read(self, key: Key) -> Optional[R]:
        with _fail_closed(), _directory(previews_dir(self._folder), create=False) as directory:
            return None if directory is None else self._read(directory, _record_name(key))

    def read_all(self) -> list[R]:
        """Every record; one unreadable record fails the whole read, so no outstanding cleanup is silently missing."""
        with _fail_closed(), _directory(previews_dir(self._folder), create=False) as directory:
            names = [] if directory is None else sorted(n for n in os.listdir(directory) if _RECORD_RE.fullmatch(n))
            found = [self._read(directory, n) for n in names if directory is not None]
            return [r for r in found if r is not None]

    def update(self, key: Key, change: Callable[[Optional[R]], R]) -> R:
        """Store ``change(record now)`` and return it, one writer at a time across processes. ``change`` must be a pure
        transition: it runs under the lock, so it never spawns, waits or calls this store. What it raises reaches the
        caller with nothing written, and so does a result of the same generation, which means no change."""
        name = _record_name(key)
        with _fail_closed(), _directory(previews_dir(self._folder), create=True) as directory:
            if directory is None:
                raise OSError("the store directory vanished")
            with _locked(directory):
                old = self._read(directory, name)
                new, payload = self._changed(key, old, change)
                if payload is not None:
                    _drop_stale_tmp(directory)
                    _replace(directory, name, payload)
                return new

    def _changed(self, key: Key, old: Optional[R], change: Callable[[Optional[R]], R]) -> tuple[R, Optional[bytes]]:
        try:
            new = change(old)
            before = 0 if old is None else old.generation
            if new.key != key or new.generation < before or (new.generation == before and old not in (None, new)):
                raise ValueError("a preview change must keep its key and advance the generation")
            if new.generation == before:
                return new, None
            payload = json.dumps(self._encode(new), allow_nan=False).encode("ascii")
        except Exception as exc:
            raise _ChangeFailed() from exc
        if len(payload) > MAX_RECORD_BYTES:
            raise ValueError("record too large")
        return new, payload
