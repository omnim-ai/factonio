"""Reads of a Workstream's run directory shared by its handoff, its plan review and its Card links: the public document
rules, the names of the private scenarios a public document must never repeat, and the one atomic write of a generated
document."""

from __future__ import annotations

import contextlib
import hashlib
import os
import stat
import uuid
from collections.abc import Callable, Iterator
from io import BufferedReader
from pathlib import Path
from typing import Optional

from .confined_fs import NotRegularFile, observed_absent, open_confined, open_parent, read_confined

DOCUMENT_MAX_BYTES = 1 << 20
Scenarios = tuple[tuple[str, str], ...]  # ``(path below the scenario directory, dir / file / empty / other)``, sorted


class DocumentChanged(OSError):
    """A document that changed while it was read: its bytes are no one version."""


class ScenariosUnusable(OSError):
    """The hidden scenario directory was listed whole and did not change: it holds a link or special file, so trying again
    cannot help. Any other `OSError` of `private_names` says nothing about it."""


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


def private_names(root: Path) -> Scenarios:
    """The entries of `scan_scenarios` for a decision that needs every name: ``()`` only when nothing is there. ``root``,
    its parent and every directory below are each opened without following a link and listed through that descriptor.
    `OSError`, naming no path, unless ``root`` is a real directory that holds only directories and regular files
    (`ScenariosUnusable`) and stays the same while it is read."""
    try:
        with open_confined(*_beside(root.parent, root.name)) as (parent, top):
            entries = _settled_entries(parent, root.name, top)
    except FileNotFoundError:
        return ()
    except OSError:
        entries = None
    unusable = entries is not None and any(kind == "other" for _, kind in entries)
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


def read_public_pair(directory: Path) -> tuple[tuple[Optional[str], str], tuple[Optional[str], str], Scenarios]:
    """`spec.md` and `acceptance.md` of the run ``directory`` as one state (`read_public_document`), and its
    `private_names`."""
    entries = private_names(directory / "holdout")
    spec, acceptance = (read_public_document(directory, name) for name in ("spec.md", "acceptance.md"))
    if read_public_document(directory, "spec.md") != spec:
        spec = None, "changed while it was read"
    return spec, acceptance, entries


def replace_public_document(directory: Path, name: str, text: str, current: Callable[[], bool]) -> None:
    """Create or atomically replace the regular file ``name`` in the run ``directory`` with ``text``, once it is on disk
    whole and ``current()`` still holds. Any other kind of entry is refused. `OSError`: nothing was replaced and no partial
    file is left."""
    parent, leaf = open_parent(*_beside(directory, name))
    partial = f".{leaf}.{uuid.uuid4().hex}.partial"
    try:
        with contextlib.suppress(FileNotFoundError):
            if not stat.S_ISREG(os.stat(leaf, dir_fd=parent, follow_symlinks=False).st_mode):
                raise NotRegularFile(f"{name} is not a regular file")
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=parent)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(text.encode("utf-8"))
                fh.flush()
                os.fsync(fh.fileno())
            if not current():
                raise OSError("the source changed")
            os.replace(partial, leaf, src_dir_fd=parent, dst_dir_fd=parent)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(partial, dir_fd=parent)
            raise
        with contextlib.suppress(OSError):  # the new file is already in place and whole
            os.fsync(parent)
    finally:
        os.close(parent)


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
