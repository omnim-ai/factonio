"""Deferred re-exports for package facades: importing a facade loads none of the modules it re-exports from."""

from __future__ import annotations

from importlib import import_module
from types import ModuleType
from typing import Any, Callable, Mapping


def lazy_exports(facade: Mapping[str, Any], exports: Mapping[str, str]) -> Callable[[str], Any]:
    """The module ``__getattr__`` of the package whose ``globals()`` are ``facade``. ``exports`` maps a relative module
    to its space-separated names: ``name``, ``alias=name`` or ``alias=`` (the module itself). Any other name resolves
    as a submodule.

    No value is cached on the facade: each lookup reads the defining module, so a patch of the facade attribute still
    wins and a failed import is raised again on the next access instead of leaving the name missing."""
    package = str(facade["__name__"])
    index: dict[str, tuple[str, str]] = {}
    for module, names in exports.items():
        for spec in names.split():
            alias, renamed, name = spec.partition("=")
            index[alias] = (module, name if renamed else alias)

    def load(module: str) -> ModuleType:
        # A loaded submodule is bound on its own package instance: a call still running while the host reloads the
        # plugin (its `sys.modules` entries are gone or replaced) keeps the modules of its own load.
        own = facade.get(module[1:])
        return own if isinstance(own, ModuleType) else import_module(module, package)

    def __getattr__(name: str) -> Any:
        if name in index:
            module, attribute = index[name]
            loaded = load(module)
            return getattr(loaded, attribute) if attribute else loaded
        if not name.startswith("__"):
            submodule = f"{package}.{name}"
            try:
                return import_module(submodule)
            except ModuleNotFoundError as exc:
                if exc.name != submodule:
                    raise
        raise AttributeError(f"module {package!r} has no attribute {name!r}")

    return __getattr__
