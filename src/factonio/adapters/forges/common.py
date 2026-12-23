"""Policy-free helpers shared by the built-in Forge Adapters: forge-command result decoding, request-field
validation (delegated to Foundation `validators`) and shell-quoted Card snippets."""

from __future__ import annotations

import json
import shlex
import subprocess
from typing import Any, Mapping, Optional

from ...foundation.ports import ChangeId, CloseChangeReq, CloseChangeResult, ForgeError, LandReq, LandResult
from ...foundation.validators import require_clean_str, validate_change_id, validate_full_sha
from ...foundation.vocabulary import CLOSE_CHANGE_REASONS, MERGE_METHODS


def command_error(proc: subprocess.CompletedProcess, what: str) -> str:
    detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
    return f"{what} failed: {detail}"


def require_ok(proc: subprocess.CompletedProcess, what: str) -> str:
    """``proc.stdout`` of a successful command; a non-zero exit raises `ForgeError`, its cause holding the code."""
    if proc.returncode != 0:
        raise ForgeError(command_error(proc, what)) from subprocess.CalledProcessError(proc.returncode, what)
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


def json_list(proc: subprocess.CompletedProcess, what: str) -> list[dict[str, Any]]:
    data = json_output(proc, what)
    if not isinstance(data, list):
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


def land_refusal(req: LandReq, change_id: ChangeId, error: str, url: Optional[str] = None) -> LandResult:
    return LandResult(ok=False, change_id=change_id, method=req.method, merged=False, url=url, error=error)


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
