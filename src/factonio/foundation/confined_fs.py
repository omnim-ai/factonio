"""Symlink-confined filesystem reads (stdlib only): walk a relative path from a trusted root without following any
symlinked component, and read one bounded regular file there. Callers keep their own invalid-file policy: every
refusal is an `OSError` (`FileNotFoundError` when an entry is missing), and `observed_absent` tells an entry that is no
regular file from one that could not be read.
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class NotRegularFile(OSError):
    """The entry was opened and is not a regular file."""


def observed_absent(exc: OSError) -> bool:
    """Whether ``exc`` shows that no regular file is there (missing, symlinked, another kind of entry). Any other error
    is a failed read, which says nothing about the file."""
    return isinstance(exc, (NotRegularFile, FileNotFoundError, NotADirectoryError)) \
        or exc.errno in (errno.ELOOP, errno.ENXIO)


def open_parent(root: Path, rel: str) -> tuple[int, str]:
    """``(descriptor of rel's parent, leaf name)``: every directory from the real ``root`` down is opened relative to
    its parent with ``O_DIRECTORY | O_NOFOLLOW``, so a symlinked or non-directory component raises `OSError`."""
    nofollow, directory = getattr(os, "O_NOFOLLOW", 0), getattr(os, "O_DIRECTORY", 0)
    if not nofollow or not directory or os.open not in os.supports_dir_fd:
        raise OSError("this platform cannot open a path without following symlinks")
    flags = os.O_RDONLY | directory | nofollow
    *parents, leaf = rel.split("/")
    fd = os.open(os.path.realpath(root), flags)
    try:
        for comp in parents:
            child = os.open(comp, flags, dir_fd=fd)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd, leaf


@contextmanager
def open_regular(root: Path, rel: str) -> Iterator[tuple[int, os.stat_result]]:
    """``(descriptor, stat)`` of the regular file ``rel`` under ``root`` (`open_parent`, leaf opened
    ``O_NOFOLLOW | O_NONBLOCK``); `OSError` for a symlinked component or a leaf that is not a regular file."""
    parent, leaf = open_parent(root, rel)
    try:
        fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0), dir_fd=parent)
    finally:
        os.close(parent)
    try:
        found = os.fstat(fd)
        if not stat.S_ISREG(found.st_mode):
            raise NotRegularFile(f"{rel} is not a regular file")
        yield fd, found
    finally:
        os.close(fd)


def read_confined(root: Path, rel: str, limit: int) -> bytes:
    """At most ``limit`` bytes of `open_regular`."""
    with open_regular(root, rel) as (fd, _), os.fdopen(fd, "rb", closefd=False) as fh:
        return fh.read(limit)
