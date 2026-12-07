"""Shared helpers of the built-in Env Runners: confined repository file reads, the `devcontainer.json` JSONC
stripper, command / config validation and result conversion. Foundation imports only."""

from __future__ import annotations

import os
import re
import shutil
import stat
from pathlib import Path
from typing import Any, Collection, Iterator, Mapping, Optional, Sequence, Union

from ...foundation.ports import EnvCommandResult, EnvRunner, EnvRunnerConfig, EnvRunnerError

MAX_CONFIG_BYTES = 256 * 1024
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_LINE_END = re.compile(r"[\r\n]")


def which_binary(name: str) -> Optional[str]:
    """The absolute path of ``name`` on the current ``PATH``, else ``None``."""
    return shutil.which(name)


def real_root(repo_root: Union[str, Path]) -> Path:
    return Path(os.path.realpath(repo_root))


def _open_confined(root: Path, rel: str) -> int:
    """A read-only fd of the regular file ``root/rel``; no path segment (nor ``rel`` itself) may be a symlink."""
    *dirs, leaf = rel.split("/")
    fd = os.open(root, os.O_RDONLY | _DIRECTORY)
    try:
        for part in dirs:
            nxt = os.open(part, os.O_RDONLY | _DIRECTORY | _NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
        leaf_fd = os.open(leaf, os.O_RDONLY | _NOFOLLOW | _NONBLOCK, dir_fd=fd)
    finally:
        os.close(fd)
    if not stat.S_ISREG(os.fstat(leaf_fd).st_mode):
        os.close(leaf_fd)
        raise EnvRunnerError(f"{rel} is not a regular file")
    return leaf_fd


def read_confined_file(root: Path, rel: str, limit: int = MAX_CONFIG_BYTES) -> bytes:
    """The bytes of the regular, non-symlinked file ``root/rel`` (at most ``limit`` bytes, else `EnvRunnerError`)."""
    try:
        fd = _open_confined(root, rel)
    except OSError as exc:
        raise EnvRunnerError(f"{rel} is missing, symlinked or unreadable ({exc.strerror})") from None
    with os.fdopen(fd, "rb") as fh:
        data = fh.read(limit + 1)
    if len(data) > limit:
        raise EnvRunnerError(f"{rel} exceeds {limit} bytes")
    return data


def _string_end(text: str, start: int) -> int:
    """Index just past the JSON string opening at ``text[start]`` (``len(text)`` when unterminated)."""
    i = start + 1
    while i < len(text):
        if text[i] == "\\":
            i += 2
        elif text[i] == '"':
            return i + 1
        else:
            i += 1
    return len(text)


def _tokens(text: str) -> Iterator[str]:
    """``text`` as whole JSON strings and single other characters, with ``//`` and ``/* */`` comments removed
    (a block comment becomes one space); an unterminated block comment raises ``ValueError``."""
    i = 0
    while i < len(text):
        if text[i] == '"':
            end = _string_end(text, i)
            yield text[i:end]
            i = end
        elif text.startswith("//", i):
            line_end = _LINE_END.search(text, i)  # CR or LF, as the Dev Containers CLI's jsonc-parser ends it
            i = len(text) if line_end is None else line_end.start()
        elif text.startswith("/*", i):
            close = text.find("*/", i + 2)
            if close < 0:
                raise ValueError("unterminated /* comment")
            yield " "
            i = close + 2
        else:
            yield text[i]
            i += 1


def strip_jsonc(text: str) -> str:
    """Strict JSON from JSONC: comments and trailing commas (a comma after a value, before ``}`` / ``]``) removed
    outside strings; any other stray comma is kept so `json.loads` still rejects it."""
    out: list[str] = []
    pending_comma: Optional[int] = None
    last: Optional[str] = None
    for token in _tokens(text):
        if token.isspace():
            out.append(token)
            continue
        if token in ("}", "]") and pending_comma is not None:
            out[pending_comma] = ""
        pending_comma = len(out) if token == "," and last not in (None, ",", "{", "[") else None
        last = token
        out.append(token)
    return "".join(out)


def validate_command(command: Any) -> Union[str, list[str]]:
    """A non-empty shell string or a non-empty argv of strings, neither containing a NUL byte."""
    if isinstance(command, str):
        if command.strip() and "\0" not in command:
            return command
    elif isinstance(command, Sequence) and command and all(isinstance(a, str) and "\0" not in a for a in command):
        return list(command)
    raise ValueError("command must be a non-empty string or a non-empty list of strings without NUL bytes")


ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")


def without_env(env: Mapping[str, str], unset_env: Collection[str]) -> dict[str, str]:
    return {k: v for k, v in env.items() if k not in unset_env}


def unset_env_argv(argv: list[str], unset_env: Collection[str]) -> list[str]:
    """``argv`` behind ``env -u NAME... --`` (sorted, de-duplicated), so each name is unset even where the runtime
    itself sets it (image ``ENV``, ``containerEnv``, mise ``[env]``) and never set to an empty string; ``argv`` as is
    when ``unset_env`` is empty. `ValueError` on anything but a plain environment variable name."""
    if not unset_env:
        return argv
    if any(not isinstance(name, str) or ENV_NAME_RE.fullmatch(name) is None for name in unset_env):
        raise ValueError("unset_env must hold only environment variable names")
    return ["env", *(arg for name in sorted(set(unset_env)) for arg in ("-u", name)), "--", *argv]


def result_from_dict(raw: Mapping[str, Any], command: Any) -> EnvCommandResult:
    """An `EnvCommandResult` from a `git_cli.run_process_captured` dict, reporting the caller's ``command``."""
    return EnvCommandResult(
        command=command, exit_code=raw["exit_code"], ok=raw["ok"], timed_out=raw["timed_out"],
        duration_s=raw["duration_s"], stdout=raw["stdout"], stderr=raw["stderr"],
        stdout_sha256=raw["stdout_sha256"], stderr_sha256=raw["stderr_sha256"],
    )


def require_runner_mapping(raw: Any, runner_id: str, allowed: frozenset[str]) -> Mapping[str, Any]:
    """``raw`` when it is a mapping naming ``runner_id`` with only ``allowed`` keys, else ``ValueError``."""
    if not isinstance(raw, Mapping) or raw.get("runner") != runner_id:
        raise ValueError(f"runtime must be a mapping with runner {runner_id!r}")
    unknown = sorted(str(k) for k in raw if k not in allowed)
    if unknown:
        raise ValueError(f"runtime for runner {runner_id!r} allows only {', '.join(sorted(allowed))}; "
                         f"got {len(unknown)} unknown key(s)")
    return raw


def revalidate(runner: EnvRunner, config: Any) -> EnvRunnerConfig:
    """``config`` re-validated by ``runner`` (a hand-built config cannot skip validation), else `EnvRunnerError`."""
    if not isinstance(config, EnvRunnerConfig) or config.runner != runner.id:
        raise EnvRunnerError(f"{runner.id} runner was given a config for another runner")
    try:
        return runner.validate_config(config.to_dict())
    except ValueError as exc:
        raise EnvRunnerError(str(exc)) from None
