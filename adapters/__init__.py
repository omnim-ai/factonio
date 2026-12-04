"""Outer-leaf adapters, registered explicitly in code (never discovered at runtime).

Only the package ``__init__`` imports this package; core modules reach an adapter through
`registries.FORGE_REGISTRY` and the `ports.ForgeAdapter` protocol, an Env Runner through
`registries.ENV_RUNNER_REGISTRY` and the `ports.EnvRunner` protocol, and a Stack Pack through
`registries.STACK_PACK_REGISTRY`.
"""

from __future__ import annotations

from ..registries import ENV_RUNNER_REGISTRY, FORGE_REGISTRY
from .forges import GitHubForgeAdapter, GitLabForgeAdapter, LocalForgeAdapter
from .runners import DevcontainerEnvRunner, HostEnvRunner, MiseEnvRunner
from .stacks import register_builtin_stack_packs


def register_builtin_adapters() -> None:
    """Register the built-in Forge Adapters, Env Runners and Stack Packs once; repeating it (a module re-import)
    is a no-op."""
    for adapter in (GitHubForgeAdapter(), LocalForgeAdapter(), GitLabForgeAdapter()):
        FORGE_REGISTRY.register_once(adapter.id, adapter)
    for runner in (HostEnvRunner(), MiseEnvRunner(), DevcontainerEnvRunner()):
        ENV_RUNNER_REGISTRY.register_once(runner.id, runner)
    register_builtin_stack_packs()
