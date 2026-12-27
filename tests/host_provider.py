"""A disposable provider for the ``observers`` suite of `check_sdk_host`. It declares the reasoning levels of some models, which
no provider that Hermes 1.1.0 or 1.1.1 brings does. It is a file of its own because Hermes loads any plugin whose source
registers a provider as that and nothing else.
"""

from __future__ import annotations

from providers import register_provider
from providers.base import ProviderProfile

LEVELS = {"declared": ("low", "high"), "without-levels": (), "with-an-unknown-level": ("low", "turbo")}


def levels(model: str) -> tuple[str, ...] | None:
    if model == "failing":
        raise RuntimeError("synthetic")
    return LEVELS.get(model)


register_provider(ProviderProfile(name="synthetic", setup_reasoning_efforts=levels))
