"""Foundation-layer ports: the `ForgeAdapter` and `EnvRunner` protocols, the declarative `StackPack` record and
their normalized, immutable data shapes.

Stdlib only and zero I/O. Core modules depend on this port (and `registries`), never on a concrete
``adapters.forges.*`` module; adapters translate one forge CLI (``gh``, ``glab``, ``git``) into these shapes and
make no policy decisions. A Change is a GitHub pull request, a GitLab merge request or a local branch; its
``change_id`` is a positive ``int`` on numbered forges and the branch name on ``local``.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping, Optional, Protocol, Sequence, Union, runtime_checkable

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
    """One CI check; ``optional`` checks never block (e.g. GitLab ``allow_failure``); adapters set ``duration_s`` only
    to a finite non-negative wall time (`vocabulary.duration_or_none`)."""

    name: str
    status: str
    url: Optional[str] = None
    optional: bool = False
    duration_s: Optional[float] = None

    def __post_init__(self) -> None:
        _require_member(self.status, CHECK_STATUSES, "check status")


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



@dataclass(frozen=True)
class StackHookDefault:
    """One always-``optional`` fallback hook a `StackPack` scaffolds; a configured ``capability`` of ``category``
    replaces ``command``."""

    name: str
    kind: str
    command: str
    category: str
    capability: str
    description: str
    optional: bool = True


@dataclass(frozen=True)
class StackPack:
    """Declarative metadata of one built-in stack (validated by `registries.validate_stack_pack`): detection
    tokens and manifests (``*.ext`` matches by suffix), fallback hooks (only on ``optional_hooks`` stacks), safe
    ``cache_env`` templates (frozen into a read-only mapping), ``regenerable_dirs`` pruned from discovery and an
    optional fallback ``mutation_template``."""

    id: str
    label: str
    stack_tokens: tuple[str, ...] = ()
    manifests: tuple[str, ...] = ()
    optional_hooks: bool = False
    default_hooks: tuple[StackHookDefault, ...] = ()
    cache_env: Mapping[str, str] = field(default_factory=dict, hash=False)  # MappingProxyType is unhashable
    regenerable_dirs: tuple[str, ...] = ()
    mutation_template: Optional[str] = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "cache_env", MappingProxyType(dict(self.cache_env)))


class EnvRunnerError(RuntimeError):
    """An `EnvRunner` cannot open a session or run a command safely (missing tool, unsafe or malformed config)."""


def _thaw(value: Any) -> Any:
    """A plain JSON-shaped copy: mappings become ``dict`` and tuples / lists become ``list``, recursively."""
    if isinstance(value, Mapping):
        return {k: _thaw(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw(v) for v in value]
    return value


@dataclass(frozen=True)
class EnvRunnerConfig:
    """A validated Harness ``runtime``: the registered ``runner`` id plus its runner-specific ``options`` (frozen
    into a read-only mapping; ``options`` never repeats ``runner``)."""

    runner: str
    options: Mapping[str, Any] = field(default_factory=dict, hash=False)  # MappingProxyType is unhashable

    def __post_init__(self) -> None:
        if not isinstance(self.runner, str) or not self.runner:
            raise ValueError("runtime runner must be a non-empty string")
        if not isinstance(self.options, Mapping) or "runner" in self.options:
            raise ValueError("runtime options must be a mapping without a 'runner' key")
        object.__setattr__(self, "options", MappingProxyType(dict(self.options)))

    def to_dict(self) -> dict[str, Any]:
        """The canonical ``runtime`` object: ``{"runner": ..., **options}`` as plain, mutable JSON values."""
        return {"runner": self.runner, **_thaw(self.options)}


@dataclass(frozen=True)
class EnvCommandResult:
    """One command run by an `EnvSession`; the digests cover the raw output bytes, ``stdout`` / ``stderr`` are
    decoded tails."""

    command: Any
    exit_code: Optional[int]
    ok: bool
    timed_out: bool
    duration_s: float
    stdout: str
    stderr: str
    stdout_sha256: str
    stderr_sha256: str

    def __post_init__(self) -> None:
        if isinstance(self.command, list):
            object.__setattr__(self, "command", tuple(self.command))

    def to_dict(self) -> dict[str, Any]:
        """The Harness command-result dict (an argv ``command`` as a ``list``)."""
        return {
            "command": list(self.command) if isinstance(self.command, tuple) else self.command,
            "exit_code": self.exit_code,
            "ok": self.ok,
            "timed_out": self.timed_out,
            "duration_s": self.duration_s,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "stdout_sha256": self.stdout_sha256,
            "stderr_sha256": self.stderr_sha256,
        }


@runtime_checkable
class EnvSession(Protocol):
    """An open execution environment: a shell-string ``command`` runs via ``sh -c``, an argv never through a shell."""

    runner_id: str

    def run(
        self, command: Union[str, Sequence[str]], *, cwd: Path, timeout: Union[int, float],
        env: Optional[Mapping[str, str]] = None,
    ) -> EnvCommandResult: ...


@runtime_checkable
class EnvRunner(Protocol):
    """One registered runtime (``host``, ``mise``, ``devcontainer``): ``validate_config`` raises ``ValueError`` on
    an invalid ``runtime`` object; ``open_session`` raises `EnvRunnerError` and releases every resource it opened."""

    id: str

    def validate_config(self, raw: Mapping[str, Any]) -> EnvRunnerConfig: ...

    def open_session(self, repo_root: Path, config: EnvRunnerConfig) -> AbstractContextManager[EnvSession]: ...
