"""Built-in Forge Adapters (`github`, `gitlab`, `local`): volatile outer leaves importing only Foundation."""

from __future__ import annotations

from .github import GitHubForgeAdapter
from .gitlab import GitLabForgeAdapter
from .local import LocalForgeAdapter

__all__ = ["GitHubForgeAdapter", "GitLabForgeAdapter", "LocalForgeAdapter"]
