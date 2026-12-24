"""Replacing files of a user's directory so that all of it can be taken back.

Nothing is ever overwritten: an original is moved aside whole, and a new file is only linked to a free name. A concurrent
edit therefore stops the swap and survives both it and its undo."""

from __future__ import annotations

import os
import stat
from contextlib import suppress
from functools import partial
from itertools import count
from pathlib import Path
from typing import Callable, Optional

Identity = tuple[int, ...]


def identity(path: Path) -> Optional[Identity]:
    """What tells one state of a file from any later one, except its ctime (a rename changes that); ``None`` for no file
    or a directory."""
    try:
        found = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    if stat.S_ISDIR(found.st_mode):
        return None
    return found.st_dev, found.st_ino, found.st_mode, found.st_size, found.st_mtime_ns


class FileSwap:
    """Changes below ``root``, each with its undo. ``aside``, a new directory on the same file system, holds the originals
    until the caller deletes it; ``OSError``, with nothing changed, when it cannot take hard links."""

    def __init__(self, root: Path, aside: Path) -> None:
        aside.mkdir()
        # Both the swap and its undo need hard links: a file system without them fails here, before any original moves.
        probe, linked = aside / "probe", aside / "probe-link"
        probe.touch()
        os.link(probe, linked, follow_symlinks=False)
        linked.unlink()
        probe.unlink()
        self._root, self._names = root, (aside / str(n) for n in count())
        self._originals: list[tuple[Path, Identity]] = []
        self._undo: list[Callable[[], None]] = []

    def undo(self) -> bool:
        """Take back every step, newest first. ``False`` when something only ``aside`` still holds could not go back."""
        complete = True
        while self._undo:
            try:
                self._undo.pop()()
            except OSError:
                complete = False
        return complete

    def originals_unchanged(self) -> bool:
        """Whether nobody wrote to an original after it was moved aside (through a file they had open)."""
        return all(identity(moved) == original for moved, original in self._originals)

    def remove(self, target: Path, original: Optional[Identity]) -> None:
        """Move the ``original`` aside, and drop the directories this leaves empty, as Git does."""
        if original is not None:
            self._move_aside(target, original)
        elif not target.is_dir():
            return
        for folder in (target, *target.parents):
            if folder == self._root:
                break
            if folder.is_dir():
                mode = stat.S_IMODE(folder.stat().st_mode)
                try:
                    folder.rmdir()
                except OSError:  # not empty
                    break
                self._undo.append(partial(_make_folder, folder, mode))

    def replace(self, target: Path, original: Optional[Identity], new: Path) -> None:
        """Move the ``original`` (``None``: there was no file) aside and ``new``, a file or a directory, to ``target``."""
        if original is not None:
            self._move_aside(target, original)
        folder = new.is_dir() and not new.is_symlink()
        for missing in reversed([d for d in (*((target,) if folder else ()), *target.parents) if not d.is_dir()]):
            missing.mkdir()
            self._undo.append(partial(_drop_folder, missing))
        if not folder:
            added = identity(new)
            os.link(new, target, follow_symlinks=False)
            self._undo.append(partial(self._take_out, target, added))
            new.unlink()

    def exchange(self, target: Path, new: Path, kept: Path) -> None:
        """Replace ``target``, a file only the caller may write, in one step; ``kept`` is a free name for the original.
        All three are on one file system, which need not be that of ``root``."""
        os.link(target, kept)
        self._undo.append(partial(os.replace, kept, target))
        os.replace(new, target)

    def _move_aside(self, target: Path, original: Identity) -> None:
        moved = next(self._names)
        if identity(target) == original:
            target.rename(moved)
            self._undo.append(partial(_put_back, moved, target, original))
            self._originals.append((moved, original))
        if identity(moved) != original:
            raise OSError("a file changed meanwhile")

    def _take_out(self, target: Path, added: Optional[Identity]) -> None:
        """Remove what `replace` added, unless somebody changed it since."""
        if added is not None and identity(target) == added:
            self._move_aside(target, added)
            self._undo.pop()  # it stays aside


def _put_back(moved: Path, target: Path, original: Identity) -> None:
    try:
        os.link(moved, target, follow_symlinks=False)
    except FileExistsError:  # a newer file of somebody else stays; only an edit of the original would be lost
        if identity(moved) != original:
            raise


def _make_folder(folder: Path, mode: int) -> None:
    folder.mkdir(exist_ok=True)
    folder.chmod(mode)


def _drop_folder(folder: Path) -> None:
    with suppress(OSError):  # it holds a file of somebody else
        folder.rmdir()
