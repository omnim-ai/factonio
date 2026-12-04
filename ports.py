"""Foundation-layer Forge Adapter port: the `ForgeAdapter` protocol and its normalized, immutable data shapes.

Stdlib only and zero I/O. Core modules depend on this port (and `registries`), never on a concrete
``adapters.forges.*`` module; adapters translate one forge CLI (``gh``, ``glab``, ``git``) into these shapes and
make no policy decisions. A Change is a GitHub pull request, a GitLab merge request or a local branch; its
``change_id`` is a positive ``int`` on numbered forges and the branch name on ``local``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Protocol, Union, runtime_checkable

ChangeId = Union[int, str]

# Normalized vocabularies every adapter maps its forge's states onto.
CHANGE_STATES: tuple[str, ...] = ("open", "merged", "closed")
CHECK_STATUSES: tuple[str, ...] = ("pass", "fail", "pending", "skipped")


class ForgeError(RuntimeError):
    """A forge command failed or returned something unusable (exit code, invalid JSON, readback mismatch)."""


class ChangeCreatedError(ForgeError):
    """The forge created the Change, but reading it back failed: callers must still report it as created."""

    def __init__(self, message: str, *, url: Optional[str] = None) -> None:
        super().__init__(message)
        self.url = url


def _require_member(value: str, allowed: tuple[str, ...], what: str) -> None:
    if value not in allowed:
        raise ValueError(f"{what} must be one of {', '.join(allowed)}; got {value!r}")


@dataclass(frozen=True)
class RepoIdentity:
    """A repository on one forge; ``host`` is ``None`` on the forge's default host (and always on ``local``)."""

    forge: str
    host: Optional[str]
    path: str
    slug: str
    local_only: bool = False


@dataclass(frozen=True)
class ChangeCheck:
    """One CI check; ``optional`` checks never block (e.g. GitLab ``allow_failure``), ``duration_s`` is a finite
    non-negative wall time when the forge reports one."""

    name: str
    status: str
    url: Optional[str] = None
    optional: bool = False
    duration_s: Optional[float] = None

    def __post_init__(self) -> None:
        _require_member(self.status, CHECK_STATUSES, "check status")
        if not isinstance(self.optional, bool):
            raise ValueError(f"check optional must be a bool; got {self.optional!r}")
        duration = self.duration_s
        if duration is not None and (type(duration) not in (int, float) or not 0 <= duration < math.inf):
            raise ValueError(f"check duration_s must be a finite non-negative number; got {duration!r}")


@dataclass(frozen=True)
class ReviewThread:
    """One unresolved review thread / resolvable discussion."""

    thread_id: str
    author: str
    body: str
    path: Optional[str] = None
    is_review_bot: bool = False
    comment_id: Optional[int] = None


@dataclass(frozen=True)
class ChangeState:
    """Live, read-only state of one Change. ``mergeable`` / ``approved`` are ``None`` when the forge cannot tell."""

    forge: str
    change_id: ChangeId
    state: str
    head_sha: str
    head_branch: str
    base_branch: str
    draft: bool = False
    mergeable: Optional[bool] = None
    approved: Optional[bool] = None
    checks: tuple[ChangeCheck, ...] = ()
    review_threads: tuple[ReviewThread, ...] = ()
    url: Optional[str] = None

    def __post_init__(self) -> None:
        _require_member(self.state, CHANGE_STATES, "change state")

    @property
    def is_open(self) -> bool:
        return self.state == "open"


@dataclass(frozen=True)
class CreateChangeReq:
    repo: RepoIdentity
    head_branch: str
    base_branch: str
    head_sha: str
    title: str
    body: str = ""
    draft: bool = False
    checkout: Optional[Path] = None


@dataclass(frozen=True)
class ChangeSummary:
    change_id: ChangeId
    head_branch: str
    base_branch: str
    head_sha: str
    title: str = ""
    draft: bool = False
    url: Optional[str] = None


@dataclass(frozen=True)
class LandReq:
    """Land ``change_id`` only while its head is exactly ``expected_head_sha`` (``method``: merge / squash / rebase;
    the local forge also lands ``fast-forward``)."""

    repo: RepoIdentity
    change_id: ChangeId
    expected_head_sha: str
    method: str
    base_branch: Optional[str] = None
    delete_branch: bool = False
    commit_title: Optional[str] = None
    checkout: Optional[Path] = None


@dataclass(frozen=True)
class LandResult:
    ok: bool
    change_id: ChangeId
    method: str
    merged: bool
    landed_sha: Optional[str] = None
    url: Optional[str] = None
    error: Optional[str] = None
    refused: bool = field(init=False)
    state: str = field(init=False)

    def __post_init__(self) -> None:
        refused = not self.ok and not self.merged
        state = "MERGED" if self.merged else ("REFUSED" if refused else "QUEUED")
        object.__setattr__(self, "refused", refused)
        object.__setattr__(self, "state", state)


@dataclass(frozen=True)
class CloseChangeReq:
    repo: RepoIdentity
    change_id: ChangeId
    reason: str
    comment: Optional[str] = None
    delete_branch: bool = False
    expected_head_sha: Optional[str] = None
    checkout: Optional[Path] = None


@dataclass(frozen=True)
class CloseChangeResult:
    ok: bool
    change_id: ChangeId
    closed: bool
    already_closed: bool = False
    head_sha: Optional[str] = None
    error: Optional[str] = None


@dataclass(frozen=True)
class RepoMetadata:
    default_branch: str
    visibility: Optional[str] = None
    url: Optional[str] = None
    has_required_checks: Optional[bool] = None
    merge_method: Optional[str] = None


@dataclass(frozen=True)
class IssueSummary:
    number: int
    title: str
    body: str = ""
    labels: tuple[str, ...] = ()
    url: Optional[str] = None


@dataclass(frozen=True)
class ForgeCardSnippets:
    """Shell-quoted, copy-pasteable commands for Build / Verify Card bodies; empty when the forge has none."""

    view_diff: str = ""
    checkout: str = ""
    create_change: str = ""


@dataclass(frozen=True)
class DoctorCheck:
    """One ``hermes factonio doctor`` probe: run ``tool`` with ``args``; ``required`` failures fail the doctor."""

    name: str
    tool: str
    args: tuple[str, ...] = field(default_factory=tuple)
    required: bool = True
    hint: str = ""


@runtime_checkable
class ForgeAdapter(Protocol):
    id: str
    workflow_globs: tuple[str, ...]
    default_host: Optional[str]

    def parse_spec(self, spec: str, *, host: Optional[str] = None) -> RepoIdentity: ...

    def repo_url(self, repo: RepoIdentity) -> Optional[str]: ...

    def change_url(self, repo: RepoIdentity, change_id: ChangeId) -> Optional[str]: ...

    def issue_url(self, repo: RepoIdentity, number: int) -> Optional[str]: ...

    def parse_origin_url(self, url: str) -> Optional[RepoIdentity]: ...

    def inspect_repo(self, repo: RepoIdentity, *, checkout: Optional[Path] = None) -> RepoMetadata: ...

    def clone_repo(self, repo: RepoIdentity, dest: Path) -> None: ...

    def inspect_change(
        self, repo: RepoIdentity, change_id: ChangeId, *, checkout: Optional[Path] = None,
        base_branch: Optional[str] = None,
    ) -> ChangeState: ...

    def create_change(self, req: CreateChangeReq) -> ChangeSummary: ...

    def land_change(self, req: LandReq) -> LandResult: ...

    def close_change(self, req: CloseChangeReq) -> CloseChangeResult: ...

    def retarget_change(self, repo: RepoIdentity, change_id: ChangeId, base_branch: str) -> None: ...

    def list_open_changes(
        self, repo: RepoIdentity, *, checkout: Optional[Path] = None, base_branch: Optional[str] = None,
    ) -> tuple[ChangeSummary, ...]: ...

    def fetch_change_refspec(self, repo: RepoIdentity, change_id: ChangeId) -> Optional[str]: ...

    def list_open_issues(self, repo: RepoIdentity, *, limit: int = 100) -> tuple[IssueSummary, ...]: ...

    def card_snippets(
        self, repo: RepoIdentity, *, change_id: Optional[ChangeId] = None, branch: Optional[str] = None,
        base_branch: Optional[str] = None,
    ) -> ForgeCardSnippets: ...

    def doctor_checks(self) -> tuple[DoctorCheck, ...]: ...
