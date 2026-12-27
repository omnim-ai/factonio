"""Which repositories, and which numbered or named Change, a forge call is about: the identity half of `ports`, which
re-exports every name here. Stdlib only and zero I/O."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Union

ChangeId = Union[int, str]


class ForgeError(RuntimeError):
    """A forge command failed or returned something unusable (exit code, invalid JSON, readback mismatch)."""


class ChangeCreatedError(ForgeError):
    """The forge created the Change, but its readback failed or did not match the request: callers must still report it
    as created. ``url`` and ``change_id`` are whatever the forge named before the failure (``None``: nothing)."""

    def __init__(self, message: str, *, url: Optional[str] = None, change_id: Optional[ChangeId] = None) -> None:
        super().__init__(message)
        self.url = url
        self.change_id = change_id


@dataclass(frozen=True)
class RepoIdentity:
    """A repository on one forge; ``host`` is ``None`` on the forge's default host (and always on ``local``)."""

    forge: str
    host: Optional[str]
    path: str
    slug: str
    local_only: bool = False


@dataclass(frozen=True, kw_only=True)
class ChangeEndpoints:
    """The repositories a Change goes between, as its forge attests them (never copied from a request): ``source_repo``
    holds the head branch and ``target_repo`` the base branch, each a repository path on the addressed host. The
    ``*_project_id`` pair is GitLab's numeric identity of the same two. ``None`` is unknown and never proves a match."""

    source_repo: Optional[str] = None
    target_repo: Optional[str] = None
    source_project_id: Optional[int] = None
    target_project_id: Optional[int] = None


@dataclass(frozen=True, kw_only=True)
class ReadChange(ChangeEndpoints):
    """How the Change merged, as `ports.ChangeMerge` has it. Only GitLab's read says so here: GitHub's Merge Gate has a query of
    its own."""

    merged_at: Optional[str] = None
    merge_sha: Optional[str] = None
