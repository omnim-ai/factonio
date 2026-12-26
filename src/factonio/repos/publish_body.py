"""Reading the text of a Change from a file: only a plain, visible one below the registered checkout."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from ..foundation.vocabulary import contains_holdout_reference

_BODY_FILE_MAX_BYTES = 1024 * 1024
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _body_file_parts(body_file: str) -> list[str]:
    """The relative path components of a ``body_file`` confined to the checkout; ``ValueError`` for an absolute
    path, an empty / ``.`` / ``..`` component, a dotfile or dot-directory (``.env``, ``.ssh``, ``.git``) or a
    barrier-tainted path."""
    parts = body_file.split("/")
    if os.path.isabs(body_file) or "\\" in body_file or contains_holdout_reference(body_file):
        raise ValueError("body_file must be a relative, barrier-clean path inside the repository checkout")
    if any(part in ("", ".", "..") or part.startswith(".") for part in parts):
        raise ValueError("body_file must not contain empty, '.', '..' or hidden (dot-prefixed) path components")
    return parts


def read_confined_body_file(cwd: Path, body_file: str) -> str:
    """UTF-8 text of the regular file ``body_file`` below ``cwd``, opened component by component relative to each
    parent descriptor with ``O_NOFOLLOW`` (a symlink at any component, a FIFO or a directory is refused)."""
    parts = _body_file_parts(body_file)
    walk = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _NOFOLLOW
    fds = [os.open(os.path.realpath(cwd), walk)]
    try:
        for name in parts[:-1]:
            fds.append(os.open(name, walk, dir_fd=fds[-1]))
        fds.append(os.open(parts[-1], os.O_RDONLY | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0), dir_fd=fds[-1]))
        if not stat.S_ISREG(os.fstat(fds[-1]).st_mode):
            raise ValueError("body_file is not a regular file")
        fh = os.fdopen(fds[-1], "rb")
        fds.pop()  # ownership moved to ``fh`` only once it exists
    finally:
        for fd in fds:
            os.close(fd)
    with fh:
        data = fh.read(_BODY_FILE_MAX_BYTES + 1)
    if len(data) > _BODY_FILE_MAX_BYTES:
        raise ValueError(f"body_file is larger than {_BODY_FILE_MAX_BYTES} bytes")
    return data.decode("utf-8")
