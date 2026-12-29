"""Reads of a Workstream's run directory shared by its handoff, its plan review and its Card links: the public document
rules and the names of the private scenarios a public document must never repeat."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from typing import Optional

from .confined_fs import open_parent, read_confined

DOCUMENT_MAX_BYTES = 1 << 20


def intact_version(root: Path, path: Path) -> bool:
    """Whether ``path`` below ``root`` is a private, unaliased regular file holding exactly the bytes its name digests,
    in a private directory reached without following a symlink. Reads only; any failure is ``False``."""
    try:
        dir_fd, leaf = open_parent(root, path.relative_to(root).as_posix())
        try:
            folder = os.fstat(dir_fd)
            fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
        finally:
            os.close(dir_fd)
        with os.fdopen(fd, "rb") as fh:
            info = os.fstat(fd)
            private = (folder.st_uid == info.st_uid == os.getuid() and not folder.st_mode & 0o077
                       and stat.S_ISREG(info.st_mode) and not stat.S_IMODE(info.st_mode) & ~0o600 and info.st_nlink == 1)
            return private and hashlib.file_digest(fh, "sha256").hexdigest() == path.stem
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


def scan_scenarios(root: Optional[Path]) -> tuple[tuple[str, str], ...]:
    """Every entry under ``root`` (no symlink followed); ``()`` when ``root`` is undeclared, missing or not a
    directory. Any other `OSError` is re-raised without the path, so a refusal never names a scenario."""
    if root is None:
        return ()
    try:
        if not stat.S_ISDIR(os.stat(root).st_mode):
            return ()
        return tuple(sorted(_walk_entries(root)))
    except FileNotFoundError:
        return ()
    except OSError as exc:
        raise OSError(f"the hidden scenario directory could not be read ({exc.strerror or type(exc).__name__})") \
            from None


def _walk_entries(root: Path) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    pending = [(root, "")]
    while pending:
        directory, prefix = pending.pop()
        with os.scandir(directory) as listing:
            for entry in listing:
                rel = f"{prefix}{entry.name}"
                if entry.is_dir(follow_symlinks=False):
                    entries.append((rel, "dir"))
                    pending.append((Path(entry.path), f"{rel}/"))
                elif entry.is_file(follow_symlinks=False):
                    entries.append((rel, "file" if entry.stat(follow_symlinks=False).st_size else "empty"))
                else:
                    entries.append((rel, "other"))
    return entries
