"""Confined, read-only access to what a preview recipe left behind (#473): its result manifest and the one artifact it
names. The rules are `verification.preview_material`'s; every filesystem error is refused with a fixed message.

A read walks pinned directory descriptors from a trusted directory without following any symlink, takes one
single-link regular file of bounded size, then proves that the file did not change while it was read and that every
name on the way still leads to what was opened.
"""

from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Sequence, Union

from ..verification.preview import Artifact
from ..verification.preview_material import (
    BAD_PATH, RESULT_MAX_BYTES, TOO_LARGE, ArtifactRef, MaterialRefused, artifact_path, check_payload, classify,
    download_name, parse_result, private_markers, size_limit,
)

UNREADABLE = "The preview material is missing or is not a plain file in its own directory."
CHANGED = "The preview material changed after it was accepted."


@dataclass(frozen=True)
class _Pinned:
    data: bytes
    identity: tuple[tuple[int, int], ...]


def _flags() -> tuple[int, int]:
    """The no-follow open flags of a directory and of a file; `OSError` where the platform lacks one."""
    names = ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK")
    if not all(getattr(os, n, 0) for n in names) or not {os.open, os.stat} <= os.supports_dir_fd \
            or os.stat not in os.supports_follow_symlinks:
        raise OSError("this platform cannot open a path without following symlinks")
    return os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def _inode(st: os.stat_result) -> tuple[int, int]:
    return st.st_dev, st.st_ino


def _version(st: os.stat_result) -> tuple[int, ...]:
    return *_inode(st), st.st_mode, st.st_nlink, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _read_file(fd: int, limit: int) -> bytes:
    """The whole single-link regular file behind ``fd``, at most ``limit`` bytes, unchanged while it was read."""
    before = os.fstat(fd)
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise MaterialRefused(UNREADABLE)
    with os.fdopen(fd, "rb", closefd=False) as fh:
        data = fh.read(limit + 1)
    if len(data) > limit:
        raise MaterialRefused(TOO_LARGE)
    if _version(os.fstat(fd)) != _version(before) or len(data) != before.st_size:
        raise MaterialRefused(CHANGED)
    return data


def _read_pinned(root: Path, rel: str, limit: int) -> _Pinned:
    """Read ``rel`` below the trusted directory ``root``, whose own last component may not be a symlink either."""
    fds: list[int] = []
    try:
        directory, leaf = _flags()
        names = rel.split("/")
        fds.append(os.open(root, directory))
        for name in names[:-1]:
            fds.append(os.open(name, directory, dir_fd=fds[-1]))
        fds.append(os.open(names[-1], leaf, dir_fd=fds[-1]))
        data = _read_file(fds[-1], limit)
        identity = tuple(_inode(os.fstat(fd)) for fd in fds)
        now = [os.stat(root, follow_symlinks=False),
               *(os.stat(n, dir_fd=fd, follow_symlinks=False) for n, fd in zip(names, fds, strict=False))]
        if tuple(map(_inode, now)) != identity:
            raise MaterialRefused(CHANGED)
        return _Pinned(data, identity)
    except OSError:
        raise MaterialRefused(UNREADABLE) from None
    finally:
        for fd in fds:
            os.close(fd)


def _markers(directory: Path, roots: Sequence[str]) -> tuple[str, ...]:
    return private_markers((*roots, str(directory), os.path.realpath(directory)))


def read_result(result_path: Path, kind: str, *, port: int, roots: Sequence[str]) -> str:
    """The validated live URL or artifact path in the manifest a successful recipe wrote (`parse_result`). ``roots``
    are the private host directories no presented value may name."""
    pinned = _read_pinned(result_path.parent, result_path.name, RESULT_MAX_BYTES)
    return parse_result(pinned.data, kind, port=port, markers=_markers(result_path.parent, roots))


def _load(data_dir: Path, rel: str, roots: Sequence[str]) -> tuple[ArtifactRef, bytes]:
    markers = _markers(data_dir, roots)
    path = artifact_path(rel, markers=markers)
    display, media_type = classify(path)
    pinned = _read_pinned(data_dir, path, size_limit(display))
    check_payload(pinned.data, display, media_type, markers=markers)
    digest = hashlib.sha256(pinned.data).hexdigest()
    return ArtifactRef(path, pinned.identity, len(pinned.data), digest, display, media_type,
                       download_name(path, digest)), pinned.data


def accept_artifact(data_dir: Path, rel: str, *, result_path: Path, roots: Sequence[str]) -> ArtifactRef:
    """Bind the artifact ``rel`` of this attempt's ``data_dir``, which may not be the result manifest itself."""
    ref, _data = _load(data_dir, rel, roots)
    try:
        manifest = _inode(os.stat(result_path, follow_symlinks=False))
    except OSError:
        raise MaterialRefused(UNREADABLE) from None
    if ref.identity[-1] == manifest:
        raise MaterialRefused(BAD_PATH)
    return ref


def _load_accepted(data_dir: Path, known: Union[ArtifactRef, Artifact], roots: Sequence[str]) -> tuple[ArtifactRef, bytes]:
    """The artifact ``known`` names, read again in full and refused unless every fact ``known`` holds is unchanged."""
    now, data = _load(data_dir, known.path, roots)
    if any(getattr(now, f.name) != getattr(known, f.name) for f in fields(known)):
        raise MaterialRefused(CHANGED)
    return now, data


def read_artifact(data_dir: Path, ref: ArtifactRef, *, roots: Sequence[str]) -> bytes:
    """The accepted bytes, while every fact ``ref`` bound still holds. Text is raw here: present an artifact only
    through `projections.preview_served`."""
    return _load_accepted(data_dir, ref, roots)[1]


def recorded_artifact(data_dir: Path, stored: Artifact, *, roots: Sequence[str]) -> ArtifactRef:
    """The accepted artifact a preview's record names, found again as exactly the same file in the same
    directories."""
    return _load_accepted(data_dir, stored, roots)[0]
