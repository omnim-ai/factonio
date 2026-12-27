"""Policy-free helpers shared by the built-in Forge Adapters: forge-command result decoding, request-field
validation (delegated to Foundation `validators`) and shell-quoted Card snippets."""

from __future__ import annotations

import json
import shlex
import subprocess
from datetime import timedelta
from typing import Any, Iterable, Mapping, Optional

from ...foundation.ports import (
    ChangeId,
    ChangeSummary,
    CloseChangeReq,
    CloseChangeResult,
    CreateChangeReq,
    ForgeAdapter,
    ForgeError,
    LandReq,
    LandResult,
    RepoIdentity,
)
from ...foundation.validators import full_sha_or_none, require_clean_str, validate_change_id, validate_full_sha
from ...foundation.vocabulary import CLOSE_CHANGE_REASONS, MERGE_METHODS, parse_iso


def command_error(proc: subprocess.CompletedProcess, what: str) -> str:
    detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
    return f"{what} failed: {detail}"


def require_ok(proc: subprocess.CompletedProcess, what: str) -> str:
    """``proc.stdout`` of a successful command; a non-zero exit raises `ForgeError`, its cause holding the command's result."""
    if proc.returncode != 0:
        raise ForgeError(command_error(proc, what)) from subprocess.CalledProcessError(
            proc.returncode, what, proc.stdout, proc.stderr)
    return str(proc.stdout or "")


def json_output(proc: subprocess.CompletedProcess, what: str) -> Any:
    """Decoded JSON stdout of a successful command; a failure or invalid JSON raises `ForgeError`."""
    text = require_ok(proc, what)
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ForgeError(f"{what} returned invalid JSON: {exc}") from None


def json_object(proc: subprocess.CompletedProcess, what: str) -> dict[str, Any]:
    data = json_output(proc, what)
    if not isinstance(data, dict):
        raise ForgeError(f"{what} returned an unexpected payload")
    return data


def json_list(proc: subprocess.CompletedProcess, what: str, *, strict: bool = False) -> list[dict[str, Any]]:
    """The objects of a decoded JSON list; anything else in it is dropped, or raises `ForgeError` when ``strict``."""
    data = json_output(proc, what)
    if not isinstance(data, list) or (strict and not all(isinstance(item, dict) for item in data)):
        raise ForgeError(f"{what} returned an unexpected payload")
    return [item for item in data if isinstance(item, dict)]


def text_field(data: Mapping[str, Any], key: str) -> str:
    value = data.get(key)
    return value if isinstance(value, str) else ""


def dict_field(data: Mapping[str, Any], key: str) -> dict[str, Any]:
    value = data.get(key)
    return value if isinstance(value, dict) else {}


def list_field(data: Mapping[str, Any], key: str) -> list[Any]:
    value = data.get(key)
    return value if isinstance(value, list) else []


def forge_sha(value: Any, what: str) -> str:
    """One full commit id a forge returned as ``what``; anything else raises `ForgeError`."""
    try:
        return validate_full_sha(value, what)
    except ValueError as exc:
        raise ForgeError(str(exc)) from None


def sole_start(starts: Iterable[Any]) -> Optional[str]:
    """The one commit that every record of a landing says its branch was at before; ``None`` when they differ, or when one names
    no commit (all zeros: the branch was created)."""
    found = {full_sha_or_none(start) for start in starts}
    start = found.pop() if len(found) == 1 else None
    return start if start and start.strip("0") else None


def days_around(merged_at: Optional[str]) -> tuple[str, str]:
    """The ISO days two before and two after a merge. What a forge records of it lies between them in every time zone; empty
    when ``merged_at`` names no day."""
    try:
        day = parse_iso(merged_at or "").date()
        return (day - timedelta(days=2)).isoformat(), (day + timedelta(days=2)).isoformat()
    except (ValueError, OverflowError):
        return "", ""


def same_repo_path(left: Optional[str], right: Optional[str]) -> bool:
    """Whether two repository paths on one host name the same repository (forges compare paths case-insensitively);
    an unknown path never matches."""
    return bool(left) and bool(right) and str(left).lower() == str(right).lower()


def cross_source(adapter: ForgeAdapter, req: CreateChangeReq) -> Optional[RepoIdentity]:
    """The repository holding the head branch when it is not the destination, else ``None``. A malformed source, or one
    on another forge or host, raises ``ValueError``: one forge call cannot address both."""
    if req.source_repo is None:
        return None
    source = adapter.parse_spec(req.source_repo.path, host=req.source_repo.host)
    target = adapter.parse_spec(req.repo.path, host=req.repo.host)
    if req.source_repo.forge != req.repo.forge or source.host != target.host:
        raise ValueError(f"source repository {source.path!r} is not on the forge and host of {target.path!r}")
    return None if same_repo_path(source.path, target.path) else source


def creation_mismatch(req: CreateChangeReq, source: Optional[RepoIdentity], found: ChangeSummary) -> Optional[str]:
    """How the live ``found`` differs from the Change ``req`` asked for (``source``: `cross_source`), or ``None`` when
    it is exactly that one. An identity the forge left unknown is a difference."""
    want_source = (source or req.repo).path
    problems = [f"{what} {actual!r}, expected {expected!r}" for what, actual, expected in (
        ("head", found.head_sha, req.head_sha.lower()), ("head branch", found.head_branch, req.head_branch),
        ("base branch", found.base_branch, req.base_branch), ("state", found.state, "open")) if actual != expected]
    problems += [f"{what} repository {actual!r}, expected {expected!r}" for what, actual, expected in (
        ("source", found.source_repo, want_source), ("target", found.target_repo, req.repo.path))
        if not same_repo_path(actual, expected)]
    if found.is_cross_repository is (source is None):
        problems.append(f"is_cross_repository {found.is_cross_repository}")
    if req.draft and not found.draft:
        problems.append("not a draft")
    return "; ".join(problems) or None


def validated_land(req: LandReq, forge: str, *, methods: tuple[str, ...] = MERGE_METHODS) -> tuple[ChangeId, str]:
    """``(change_id, expected_head_sha)`` of a land request whose ``method`` is one of ``methods``; an invalid field
    raises ``ValueError``."""
    change_id = validate_change_id(req.change_id, forge=forge)
    sha = validate_full_sha(req.expected_head_sha)
    if req.method not in methods:
        raise ValueError(f"method must be one of {', '.join(methods)}; got {req.method!r}")
    return change_id, sha


def validated_close(req: CloseChangeReq, forge: str) -> tuple[ChangeId, Optional[str]]:
    """``(change_id, expected_head_sha or None)`` of a close request; an invalid field raises ``ValueError``."""
    change_id = validate_change_id(req.change_id, forge=forge)
    if req.reason not in CLOSE_CHANGE_REASONS:
        raise ValueError(f"reason must be one of {', '.join(CLOSE_CHANGE_REASONS)}; got {req.reason!r}")
    require_clean_str(req.comment, "comment", optional=True)
    sha = None if req.expected_head_sha is None else validate_full_sha(req.expected_head_sha)
    return change_id, sha


def land_refusal(req: LandReq, change_id: ChangeId, error: str, url: Optional[str] = None, *, unconfirmed: bool = False) -> LandResult:
    return LandResult(ok=False, change_id=change_id, method=req.method, merged=False, url=url, error=error, unconfirmed=unconfirmed)


def close_outcome(change_id: ChangeId, closed: bool, head: Optional[str], failure: Optional[str],
                  readback: str) -> CloseChangeResult:
    """A close readback: ``closed`` is the forge's state after the command, so a close that succeeded before a
    later step (branch deletion) failed still reports ``closed`` with a ``closed, but ...`` error."""
    if closed:
        error = None if failure is None else f"closed, but {failure}"
    else:
        error = failure or readback
    return CloseChangeResult(ok=closed, change_id=change_id, closed=closed, head_sha=head, error=error)


def shell_command(tool: str, args: list[str], env: Optional[Mapping[str, str]] = None) -> str:
    """``tool args...`` as one shell-quoted line (for a human to paste), prefixed by ``K=V`` from ``env``."""
    prefix = [f"{k}={shlex.quote(v)}" for k, v in (env or {}).items()]
    return " ".join([*prefix, shlex.quote(tool), *(shlex.quote(a) for a in args)])
