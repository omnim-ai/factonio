"""Built-in Formal Backends: `ports.FormalBackend` adapters that stage files in a throwaway temp dir and spawn argv
lists only through `git_cli.run_process_captured`, importing only Foundation plus `formal_verification`, registered
into `registries.FORMAL_BACKEND_REGISTRY`."""

from __future__ import annotations

from ...foundation.registries import FORMAL_BACKEND_REGISTRY
from .quint import QuintFormalBackend
from .tlc import TlcFormalBackend


def register_builtin_formal_backends() -> None:
    """Register the built-in Formal Backends (``quint``, the default, and the opt-in ``tlc``) once; repeating it
    is a no-op."""
    for backend in (QuintFormalBackend(), TlcFormalBackend()):
        FORMAL_BACKEND_REGISTRY.register_once(backend.id, backend)
