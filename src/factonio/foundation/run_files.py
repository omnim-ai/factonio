"""Reads of a Workstream's run directory shared by its handoff, its plan review and its Card links: the public document
rules, the names of the private scenarios a public document must never repeat, and the one write of generated
documents."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
import uuid
from collections.abc import Callable, Iterator, Mapping
from io import BufferedReader
from pathlib import Path
from typing import NamedTuple, Optional

from .confined_fs import NotRegularFile, observed_absent, open_confined, open_parent, read_confined

DOCUMENT_MAX_BYTES = 1 << 20
Scenarios = tuple[tuple[str, str], ...]  # ``(path below the scenario directory, dir / file / empty / other)``, sorted


class DocumentChanged(OSError):
    """A document that changed while it was read: its bytes are no one version."""


class ScenariosUnusable(OSError):
    """The hidden scenario directory was listed whole and did not change: it holds a link or special file, so trying again
    cannot help. Any other `OSError` of `private_names` says nothing about it."""


class AmendmentSourceUnavailable(ValueError):
    """A fixed refusal: no part of the unreadable plan belongs in the reply."""

    def __init__(self) -> None:
        super().__init__("The recorded plan cannot be read. No amendment was started.")


class NotRestored(OSError):
    """A refused replacement that could not be undone for each document in ``backups``: its previous file is kept beside it
    under that name, ``None`` when there was no file before and the new one could not be removed."""

    def __init__(self, backups: Mapping[str, Optional[str]]) -> None:
        super().__init__("a refused replacement could not be undone")
        self.backups = dict(backups)


@contextlib.contextmanager
def _open_private(root: Path, path: Path) -> Iterator[BufferedReader]:
    """``path`` below ``root``, open for reading: a private, unaliased regular file in a private directory reached without
    following a symlink; else `OSError` (`FileNotFoundError` when it is missing)."""
    with open_confined(root, path.relative_to(root).as_posix()) as (parent, fd), os.fdopen(fd, "rb", closefd=False) as fh:
        folder, info = os.fstat(parent), os.fstat(fd)
        if not (folder.st_uid == info.st_uid == os.getuid() and not folder.st_mode & 0o077
                and stat.S_ISREG(info.st_mode) and not stat.S_IMODE(info.st_mode) & ~0o600 and info.st_nlink == 1):
            raise NotRegularFile("not a private regular file")
        yield fh


def read_private(root: Path, path: Path, limit: int) -> bytes:
    """The whole private file ``path`` (`_open_private`), of which at most ``limit`` bytes and one more are ever read, also
    while it grows; `OSError` when it holds more."""
    with _open_private(root, path) as fh:
        raw = fh.read(limit + 1)
    if len(raw) > limit:
        raise OSError("the private file is larger than its limit")
    return raw


_KEY_BYTES = 32
_SEAL = b"\n<!-- factonio version %s -->\n"
_SEAL_RE = re.compile(rb"\n<!-- factonio version [0-9a-f]{32} -->\n\Z")
SEAL_BYTES = len(_SEAL % (b"0" * 32))


def _key(root: Path, path: Path) -> bytes:
    """The random key in ``path``, alone in its private directory: made once, by whoever needs it first, and never replaced."""
    try:
        key = read_private(root, path, _KEY_BYTES)
    except FileNotFoundError:
        home = path.parent.parent
        home.mkdir(parents=True, exist_ok=True)
        made = Path(tempfile.mkdtemp(prefix=f".{path.parent.name}.", dir=home))
        try:
            with open(os.open(made / path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as fh:
                fh.write(secrets.token_bytes(_KEY_BYTES))
                fh.flush()
                os.fsync(fh.fileno())
            with contextlib.suppress(OSError):  # refused when another process was first: a directory with a key is never replaced
                os.rename(made, path.parent)
        finally:
            shutil.rmtree(made, ignore_errors=True)
        key = read_private(root, path, _KEY_BYTES)
    if len(key) != _KEY_BYTES:
        raise OSError("the private digest key is damaged")
    return key


def keyed_digest(root: Path, path: Path, data: bytes) -> str:
    return hmac.new(_key(root, path), data, "sha256").hexdigest()


def document_copy(text: str, name: str) -> str:
    """Project a definition as data, not serialized prose: withholding must not break its JSON."""
    from .private_text import for_record

    if name != "definition.json":
        return str(for_record(text))
    fields = json.loads(text)
    clean = for_record(fields)
    return text if fields == clean else json.dumps(clean, ensure_ascii=False, indent=2) + "\n"


def seal(data: bytes, mark: str, *, name: str = "") -> bytes:
    """The safe copy and the mark of the original. The file checksum covers both."""
    return document_copy(data.decode("utf-8"), name).encode("utf-8") + _SEAL % mark[:32].encode("ascii")


def unseal(raw: bytes) -> bytes:
    if not _SEAL_RE.search(raw):
        raise ValueError("The recorded document is damaged.")
    return raw[:-SEAL_BYTES]


def intact_version(root: Path, path: Path) -> bool:
    """Whether ``path`` is a private file (`_open_private`) holding exactly the bytes its name digests, read in small pieces
    whatever its size. Reads only; any failure is ``False``."""
    try:
        with _open_private(root, path) as fh:
            return hashlib.file_digest(fh, "sha256").hexdigest() == path.stem
    except (OSError, ValueError):
        return False


def document_text(raw: bytes) -> str:
    """The text of a public document read up to one byte past `DOCUMENT_MAX_BYTES`; ``ValueError`` with a fixed public
    predicate when it is oversized, not UTF-8 or blank."""
    if len(raw) > DOCUMENT_MAX_BYTES:
        raise ValueError("is larger than 1 MiB")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("is not valid UTF-8") from None
    if not text.strip():
        raise ValueError("is blank")
    return text


def is_public_document(raw: bytes) -> bool:
    """Whether `observe_public_document` has a text for a regular file holding ``raw``."""
    try:
        return "\0" not in document_text(raw)
    except ValueError:
        return False


def confined_document(root: Path, path: Path) -> tuple[Optional[str], str]:
    """``(text, token)`` of the document ``path`` below ``root``: one regular file reached without following any symlinked
    component and read whole. ``text`` is ``None`` when it is missing, not regular, over `DOCUMENT_MAX_BYTES`, not UTF-8
    or holds a NUL; ``token`` is the bytes' SHA-256, ``absent`` without a file, else ``unreadable``."""
    try:
        raw = read_confined(root, path.relative_to(root).as_posix(), DOCUMENT_MAX_BYTES + 1)
    except FileNotFoundError:
        return None, "absent"
    except (OSError, ValueError):
        return None, "unreadable"
    try:
        text: Optional[str] = raw.decode("utf-8") if len(raw) <= DOCUMENT_MAX_BYTES and b"\0" not in raw else None
    except UnicodeDecodeError:
        text = None
    return text, hashlib.sha256(raw).hexdigest()


def _beside(directory: Path, name: str) -> tuple[Path, str]:
    return directory.parent, f"{directory.name}/{name}"


def read_public_document(directory: Path, name: str) -> tuple[Optional[str], str]:
    """`observe_public_document`, a failed read being no text too."""
    try:
        return observe_public_document(directory, name)
    except DocumentChanged:
        return None, "changed while it was read"
    except (OSError, ValueError):
        return None, "is not a readable regular file"


def observe_public_document(directory: Path, name: str) -> tuple[Optional[str], str]:
    """``(exact text, "")`` of ``name`` in the run ``directory``, neither reached through a symlink, else ``(None, a fixed
    public predicate)``, empty when the file is missing or empty. `OSError` when it could not be read or changed
    meanwhile (`DocumentChanged`), which says nothing about the document."""
    try:
        with open_confined(*_beside(directory, name)) as (_, fd), os.fdopen(fd, "rb", closefd=False) as fh:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode):
                return None, "is not a readable regular file"
            raw, after = fh.read(DOCUMENT_MAX_BYTES + 1), os.fstat(fd)
    except FileNotFoundError:
        return None, ""
    except OSError as exc:
        if not observed_absent(exc) and not isinstance(exc, IsADirectoryError):
            raise
        return None, "is not a readable regular file"
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) \
            or len(raw) != min(before.st_size, DOCUMENT_MAX_BYTES + 1):
        raise DocumentChanged(f"{name} changed while it was read")
    if not raw:
        return None, ""
    try:
        text = document_text(raw)
    except ValueError as exc:
        return None, str(exc)
    return (None, "holds a NUL character") if "\0" in text else (text, "")


def private_names(root: Path, *, include_special: bool = False) -> Scenarios:
    """The entries of `scan_scenarios` for a decision that needs every name: ``()`` only when nothing is there. ``root``,
    its parent and every directory below are each opened without following a link and listed through that descriptor.
    `OSError`, naming no path, unless ``root`` is a real directory that holds only directories and regular files
    (`ScenariosUnusable`) and stays the same while it is read. For checking an existing receipt only,
    ``include_special`` counts the names of links and special files without opening them."""
    try:
        with open_confined(*_beside(root.parent, root.name)) as (parent, top):
            entries = _settled_entries(parent, root.name, top)
    except FileNotFoundError:
        return ()
    except OSError:
        entries = None
    unusable = not include_special and entries is not None and any(kind == "other" for _, kind in entries)
    if entries is None or unusable:
        raise (ScenariosUnusable if unusable else OSError)(
            "the hidden scenario directory could not be read (it is or holds a link or special file, cannot be listed or "
            "changed meanwhile)")
    return entries


def _settled_entries(parent: int, name: str, top: int) -> Optional[Scenarios]:
    """Every entry under the open directory ``top``, still ``name`` in ``parent``, as two listings in a row agree; ``None``
    when they do not or one fails (what was opened is never absent)."""
    try:
        first, second = list[int](), list[int]()
        entries = sorted(_walk_entries(top, times=first))
        # btrfs lists only what was there when a descriptor was opened: a new one, and the times for what came after that.
        again = os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=top)
        try:
            same = sorted(_walk_entries(again, times=second)) == entries and sorted(first) == sorted(second) \
                and os.path.samestat(os.fstat(top), os.stat(name, dir_fd=parent, follow_symlinks=False))
        finally:
            os.close(again)
    except (OSError, RecursionError):
        return None
    return tuple(entries) if same else None


def replace_public_document(directory: Path, name: str, text: str, current: Callable[[], bool]) -> None:
    """`replace_public_documents` of the one document ``name``, which is atomic."""
    replace_public_documents(directory, {name: text}, current)


def replace_public_documents(directory: Path, texts: Mapping[str, str], current: Callable[[], bool],
                             settled: Optional[Callable[[], bool]] = None) -> None:
    """Create or replace each regular file ``name: text`` in the run ``directory``, once all are on disk whole and
    ``current()`` still holds; ``settled()`` then judges them in place. Any other kind of entry is refused. `OSError`: each
    file moved so far was undone, back to its previous version or to no file, and no other file is left (`NotRestored`:
    except what it says). A change by another program is left alone when the check before that undo sees it. One saved
    after that check is overwritten by the previous version, or deleted when there was none, and nothing reports it. Each
    file is replaced atomically, the set is not: a process killed between two leaves them from two versions, which a reader
    must compare. A call that may undo a move (several files, or ``settled``) is the only call to write in ``directory``
    until it returns: `BlockingIOError`, before any change, while another call writes there, and for any other meanwhile.
    That lock coordinates these calls, not an editor."""
    parent, _ = open_parent(*_beside(directory, "-"))
    try:
        alone = settled is not None or len(texts) > 1
        fcntl.flock(parent, (fcntl.LOCK_EX if alone else fcntl.LOCK_SH) | fcntl.LOCK_NB)  # until ``parent`` is closed
        for name in texts:
            with contextlib.suppress(FileNotFoundError):
                if not stat.S_ISREG(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode):
                    raise NotRegularFile(f"{name} is not a regular file")
        with contextlib.ExitStack() as cleanup:
            staged = {name: _stage(parent, name, text, cleanup) for name, text in texts.items()}
            if not current():
                raise OSError("the source changed")
            _swap(parent, staged, settled)
        with contextlib.suppress(OSError):  # the new files are already in place and whole
            os.fsync(parent)
    finally:
        os.close(parent)


class _Staged(NamedTuple):
    """A new file: its private name until it is moved, its bytes and a descriptor that identifies it under any name."""

    partial: str
    data: bytes
    fd: int


def _discard(parent: int, name: str) -> None:
    with contextlib.suppress(OSError):
        os.unlink(name, dir_fd=parent)


def _beside_name(name: str, kind: str) -> str:
    return f".{name}.{uuid.uuid4().hex}.{kind}"


def _stage(parent: int, name: str, text: str, cleanup: contextlib.ExitStack) -> _Staged:
    """A new private file in ``parent`` that holds ``text``, synced and read back; closed, and gone unless moved, after
    ``cleanup``."""
    partial, data = _beside_name(name, "partial"), document_copy(text, name).encode("utf-8")
    fd = os.open(partial, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=parent)
    cleanup.callback(os.close, fd)
    cleanup.callback(_discard, parent, partial)
    with os.fdopen(fd, "wb", closefd=False) as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fd)
    if os.pread(fd, len(data) + 1, 0) != data:
        raise OSError("the staged document does not hold its text")
    return _Staged(partial, data, fd)


def _swap(parent: int, staged: Mapping[str, _Staged], settled: Optional[Callable[[], bool]]) -> None:
    """Move each staged file onto its name; when one fails or ``settled()`` does not hold, `_restore` undoes each move
    unless it sees another writer's change. `NotRestored` names only the undos that failed, never an external save that
    a successful undo overwrote or deleted."""
    *_, last = staged
    kept: dict[str, Optional[str]] = {}
    try:
        for name, new in staged.items():
            if settled is not None or name != last:  # nothing can fail after the last move otherwise
                kept[name] = _keep(parent, name)
            os.replace(new.partial, name, src_dir_fd=parent, dst_dir_fd=parent)
        if settled is not None and not settled():
            raise OSError("the new documents were not accepted")
    except BaseException as exc:
        stuck = {name: previous for name, previous in kept.items() if not _restore(parent, name, staged[name], previous)}
        if stuck:
            raise NotRestored(stuck) from exc
        raise
    for previous in kept.values():
        if previous is not None:
            _discard(parent, previous)


def _keep(parent: int, name: str) -> Optional[str]:
    """A second name of the current file ``name``; ``None`` when there is no file."""
    previous = _beside_name(name, "previous")
    try:
        os.link(name, previous, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return None
    return previous


def _restore(parent: int, name: str, new: _Staged, previous: Optional[str]) -> bool:
    """Whether ``name`` is ``previous`` again (no file for ``None``), or was left alone because it is not, or no longer,
    the file ``new`` with its own bytes when checked. An external save after that check but before the move or removal is
    overwritten by ``previous``, or deleted for ``None``, and still ``True``. ``previous`` is kept on ``False``."""
    try:
        if _in_place(parent, name, new):
            if previous is None:
                os.unlink(name, dir_fd=parent)
            else:
                os.replace(previous, name, src_dir_fd=parent, dst_dir_fd=parent)
    except OSError:
        return False
    if previous is not None:
        _discard(parent, previous)
    return True


def _in_place(parent: int, name: str, new: _Staged) -> bool:
    try:
        entry = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return os.path.samestat(entry, os.fstat(new.fd)) and os.pread(new.fd, len(new.data) + 1, 0) == new.data


def scan_scenarios(root: Optional[Path]) -> Scenarios:
    """Every entry under ``root`` (no symlink followed); ``()`` when ``root`` is undeclared, missing or not a
    directory. Any other `OSError` is re-raised without the path, so a refusal never names a scenario."""
    if root is None:
        return ()
    try:
        if not stat.S_ISDIR(os.stat(root).st_mode):
            return ()
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            return tuple(sorted(_walk_entries(fd)))
        finally:
            os.close(fd)
    except FileNotFoundError:
        return ()
    except OSError as exc:
        raise OSError(f"the hidden scenario directory could not be read ({exc.strerror or type(exc).__name__})") \
            from None


def _walk_entries(directory: int, prefix: str = "", times: Optional[list[int]] = None) -> list[tuple[str, str]]:
    """Every entry below the open ``directory``; each directory in it is listed through its own descriptor, never by path.
    ``times`` gains the modification time of each directory once it is listed."""
    entries: list[tuple[str, str]] = []
    with os.scandir(directory) as listing:
        for entry in listing:
            rel = f"{prefix}{entry.name}"
            if entry.is_dir(follow_symlinks=False):
                child = os.open(entry.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                try:
                    entries += [(rel, "dir"), *_walk_entries(child, f"{rel}/", times)]
                finally:
                    os.close(child)
            elif entry.is_file(follow_symlinks=False):
                entries.append((rel, "file" if entry.stat(follow_symlinks=False).st_size else "empty"))
            else:
                entries.append((rel, "other"))
    if times is not None:
        times.append(os.fstat(directory).st_mtime_ns)
    return entries
