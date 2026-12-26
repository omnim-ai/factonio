"""Worker revision isolation: a Kanban worker imports every Factonio module of its run from an in-memory copy taken at
registration, so an installation updated in place never mixes two revisions in one worker."""

from __future__ import annotations

import logging
import os
import sys
from importlib.machinery import BYTECODE_SUFFIXES, SOURCE_SUFFIXES, ModuleSpec, SourceFileLoader
from importlib.util import cache_from_source, spec_from_file_location
from types import ModuleType
from typing import Any, Mapping, NamedTuple, Optional

logger = logging.getLogger("factonio")

_CODE_SUFFIXES = (*SOURCE_SUFFIXES, *BYTECODE_SUFFIXES)
_INIT = "__init__.py"


class _File(NamedTuple):
    data: bytes
    mtime: float


class _Snapshot(NamedTuple):
    modules: Mapping[str, str]  # module name -> source path
    files: Mapping[str, _File]  # source and cached bytecode by path


def _read(path: str) -> _File:
    with open(path, "rb") as handle:
        return _File(handle.read(), os.fstat(handle.fileno()).st_mtime)


def _snapshot(package: str, directory: str) -> _Snapshot:
    """Every module below ``package`` with its cached bytecode; an unreadable source or directory raises."""
    modules: dict[str, str] = {}
    files: dict[str, _File] = {}
    pending = [(package, directory)]
    while pending:
        name, folder = pending.pop()
        with os.scandir(folder) as scan:
            entries = {entry.name: entry for entry in scan}
        if _INIT not in entries:  # data, such as the harness templates
            continue
        for filename, entry in entries.items():
            stem, suffix = os.path.splitext(filename)
            if not stem.isidentifier() or filename == "__pycache__":
                continue
            if suffix == ".py":
                modules[name if filename == _INIT else f"{name}.{stem}"] = entry.path
                files[entry.path] = _read(entry.path)
                try:
                    cached = cache_from_source(entry.path)
                    files[cached] = _read(cached)
                except (OSError, NotImplementedError):
                    pass  # not compiled yet: the loader compiles the copied source
            elif not suffix and entry.is_dir():
                pending.append((f"{name}.{stem}", entry.path))
    return _Snapshot(modules, files)


class _SnapshotLoader(SourceFileLoader):
    """The ordinary source loader (bytecode validation included) reading code from the copy only."""

    def __init__(self, fullname: str, path: str, files: Mapping[str, _File]) -> None:
        super().__init__(fullname, path)
        self._files = files

    def _file(self, path: str) -> _File:
        if path not in self._files:
            raise FileNotFoundError(f"not in this worker's Factonio revision: {os.path.basename(path)}")
        return self._files[path]

    def get_data(self, path: str) -> bytes:
        return self._file(path).data if path.endswith(_CODE_SUFFIXES) else super().get_data(path)

    def path_stats(self, path: str) -> Mapping[str, Any]:
        file = self._file(path)
        return {"mtime": file.mtime, "size": len(file.data)}

    def set_data(self, path: str, data: Any, *, _mode: int = 0o666) -> None:
        """Never cache bytecode of this copy beside an installation that may already be another revision."""


class RevisionFinder:
    """Serves the submodules of the package instance this module was loaded with, never those of a later load.
    Without a snapshot (isolation failed) it refuses every import, so each gate that needs one fails closed."""

    def __init__(self, package: ModuleType, snapshot: Optional[_Snapshot], error: str = "") -> None:
        self.package, self._snapshot, self._error = package, snapshot, error

    def current(self) -> bool:
        return sys.modules.get(__name__.rsplit(".", 2)[0]) is self.package

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> Optional[ModuleSpec]:
        if not fullname.startswith(f"{self.package.__name__}.") or not self.current():
            return None
        if self._snapshot is None:
            raise ImportError(self._error, name=fullname)
        source = self._snapshot.modules.get(fullname)
        if source is None:  # never fall through to the installation on disk
            raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)
        folder, filename = os.path.split(source)
        return spec_from_file_location(fullname, source, loader=_SnapshotLoader(fullname, source, self._snapshot.files),
                                       submodule_search_locations=[folder] if filename == _INIT else None)


def pin_worker_revision() -> None:
    """Bind this loaded Factonio package to the code installed now, for the life of the instance. Never raises:
    Hermes would skip the plugin and its gates with it. After a failure nothing more is imported from disk, so
    protected calls stay refused and ``kanban_block`` stays available."""
    package = sys.modules[__name__.rsplit(".", 2)[0]]
    # By class name: a reloaded plugin has its own copy of this module.
    ours: list[Any] = [f for f in sys.meta_path if type(f).__name__ == RevisionFinder.__name__]
    if any(f.package is package for f in ours):
        return
    try:
        finder = RevisionFinder(package, _snapshot(package.__name__, package.__path__[0]))
    except Exception as exc:
        logger.error("factonio worker revision isolation failed: %s", type(exc).__name__)
        finder = RevisionFinder(package, None, "this worker could not keep its own copy of the Factonio code "
                                               f"({type(exc).__name__}); start a new worker run")
    stale = [f for f in ours if not f.current()]
    sys.meta_path[:] = [finder, *(f for f in sys.meta_path if f not in stale)]
