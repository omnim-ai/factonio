"""Foundation-layer explicit adapter registries (zero I/O, no runtime plugin loaders).

Adapters are registered in code, once, by ``adapters.register_builtin_adapters()`` on package import; there is no
entry-point, ``pluggy`` or drop-in-directory discovery. A duplicate id is a programming error and raises.
"""

from __future__ import annotations

import re
from typing import Any, Generic, Mapping, Optional, TypeVar

from .ports import ForgeAdapter
from .validators import is_local_only_entry
from .vocabulary import FORGE_IDS

T = TypeVar("T")

ADAPTER_ID_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")
# Only the two public SaaS hosts identify a forge; any other host is ambiguous (GHES or self-managed GitLab).
KNOWN_FORGE_HOSTS: dict[str, str] = {"github.com": "github", "gitlab.com": "gitlab"}


class UnknownAdapterError(KeyError):
    """No adapter is registered under the requested id."""


class Registry(Generic[T]):
    """An insertion-ordered ``id -> adapter`` map that refuses invalid and duplicate ids."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self._items: dict[str, T] = {}

    def register(self, item_id: str, adapter: T) -> T:
        if not isinstance(item_id, str) or ADAPTER_ID_RE.fullmatch(item_id) is None:
            raise ValueError(f"{self.kind} adapter id must match {ADAPTER_ID_RE.pattern}; got {item_id!r}")
        if item_id in self._items:
            raise ValueError(f"duplicate {self.kind} adapter id {item_id!r}")
        self._items[item_id] = adapter
        return adapter

    def register_once(self, item_id: str, adapter: T) -> T:
        """`register`, but a re-registration of the same adapter class (module re-import) returns the existing
        adapter; a different class under a taken id still raises."""
        existing = self._items.get(item_id) if isinstance(item_id, str) else None
        if existing is None:
            return self.register(item_id, adapter)
        if type(existing) is not type(adapter):
            raise ValueError(
                f"conflicting {self.kind} adapter for id {item_id!r}: {type(existing).__name__} is registered, "
                f"got {type(adapter).__name__}"
            )
        return existing

    def get(self, item_id: str) -> T:
        try:
            return self._items[item_id]
        except (KeyError, TypeError):
            known = ", ".join(self._items) or "none"
            raise UnknownAdapterError(f"unknown {self.kind} adapter {item_id!r} (registered: {known})") from None

    def has(self, item_id: Any) -> bool:
        return isinstance(item_id, str) and item_id in self._items

    def ids(self) -> tuple[str, ...]:
        return tuple(self._items)

    def items(self) -> tuple[tuple[str, T], ...]:
        return tuple(self._items.items())


FORGE_REGISTRY: Registry[ForgeAdapter] = Registry("forge")


def resolve_repo_forge_id(entry: Mapping[str, Any]) -> str:
    """The forge id of a registry entry: its explicit ``forge`` (one of `FORGE_IDS`, else ``ValueError``), or for a
    legacy entry without one, ``local`` when it is local-only (``local_only`` / ``local/`` owner) else ``github``."""
    forge = entry.get("forge") if isinstance(entry, Mapping) else None
    if forge is None:
        return "local" if is_local_only_entry(entry) else "github"
    if not isinstance(forge, str) or forge not in FORGE_IDS:
        raise ValueError(f"forge must be one of {', '.join(FORGE_IDS)}; got {forge!r}")
    return forge


def infer_forge_from_url_host(host: Any) -> Optional[str]:
    """``github`` for ``github.com``, ``gitlab`` for ``gitlab.com`` (with or without a ``:port``); ``None`` for any
    other host so callers fail closed on ambiguous self-hosted URLs instead of guessing."""
    return KNOWN_FORGE_HOSTS.get(host.rsplit(":", 1)[0]) if isinstance(host, str) else None
