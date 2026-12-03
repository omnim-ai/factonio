"""Outer-leaf adapters, registered explicitly in code (never discovered at runtime).

Only the package ``__init__`` imports this package; core modules reach an adapter through
`registries.FORGE_REGISTRY` and the `ports.ForgeAdapter` protocol.
"""

from __future__ import annotations

from ..registries import FORGE_REGISTRY
from .forges import GitHubForgeAdapter, GitLabForgeAdapter, LocalForgeAdapter


def register_builtin_adapters() -> None:
    """Register the built-in Forge Adapters once; repeating it (a module re-import) is a no-op."""
    for adapter in (GitHubForgeAdapter(), LocalForgeAdapter(), GitLabForgeAdapter()):
        FORGE_REGISTRY.register_once(adapter.id, adapter)
