"""The opt-in ``mise`` Env Runner: every command runs through ``mise exec [tools...] -- ...`` as an explicit argv."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional, Sequence, Union

from ...foundation.git_cli import minimal_subprocess_env, run_process_captured
from ...foundation.ports import EnvCommandResult, EnvRunnerConfig, EnvRunnerError, EnvSession
from ...foundation.validators import validate_mise_tool_spec, validate_runner_rel_path
from .common import (
    read_confined_file,
    real_root,
    require_runner_mapping,
    result_from_dict,
    revalidate,
    validate_command,
    which_binary,
)

MAX_MISE_TOOLS = 16
_MISE_KEYS = frozenset({"runner", "config_file", "tools"})


def _validate_tools(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_MISE_TOOLS:
        raise ValueError(f"runtime.tools must be a list of 1 to {MAX_MISE_TOOLS} 'name@version' tool specs")
    tools = tuple(validate_mise_tool_spec(t, "runtime.tools") for t in value)
    if len(set(tools)) != len(tools):
        raise ValueError("runtime.tools must not repeat a tool spec")
    return tools


class MiseEnvSession:
    runner_id = "mise"

    def __init__(self, mise_bin: str, tools: tuple[str, ...], extra_env: Mapping[str, str]) -> None:
        self.mise_bin = mise_bin
        self.tools = tools
        self.extra_env = dict(extra_env)

    def argv(self, command: Union[str, list[str]]) -> list[str]:
        inner = ["sh", "-c", command] if isinstance(command, str) else command
        return [self.mise_bin, "exec", *self.tools, "--", *inner]

    def run(
        self, command: Union[str, Sequence[str]], *, cwd: Path, timeout: Union[int, float],
        env: Optional[Mapping[str, str]] = None,
    ) -> EnvCommandResult:
        """Run ``command`` under ``mise exec`` (``shell=False``); ``env=None`` means `minimal_subprocess_env()`."""
        argv = self.argv(validate_command(command))
        child_env = {**(minimal_subprocess_env() if env is None else env), **self.extra_env}
        return result_from_dict(run_process_captured(argv, cwd, timeout, child_env), command)


class MiseEnvRunner:
    id = "mise"

    def validate_config(self, raw: Mapping[str, Any]) -> EnvRunnerConfig:
        """``{"runner": "mise"}`` plus an optional ``config_file`` (repository-relative) and ``tools`` (1 to
        `MAX_MISE_TOOLS` unique ``name@version`` specs)."""
        require_runner_mapping(raw, self.id, _MISE_KEYS)
        options: dict[str, Any] = {}
        if "config_file" in raw:
            options["config_file"] = validate_runner_rel_path(raw["config_file"], "runtime.config_file")
        if "tools" in raw:
            options["tools"] = _validate_tools(raw["tools"])
        return EnvRunnerConfig(self.id, options)

    @contextlib.contextmanager
    def open_session(self, repo_root: Path, config: EnvRunnerConfig) -> Iterator[EnvSession]:
        """`EnvRunnerError` unless ``mise`` is on ``PATH`` and a declared ``config_file`` is a regular,
        non-symlinked file inside ``repo_root``."""
        cfg = revalidate(self, config)
        mise_bin = which_binary("mise")
        if mise_bin is None:
            raise EnvRunnerError("the mise runtime needs the `mise` binary on PATH")
        extra: dict[str, str] = {}
        config_file = cfg.options.get("config_file")
        if config_file is not None:
            root = real_root(repo_root)
            read_confined_file(root, config_file)
            extra["MISE_CONFIG_FILE"] = str(root / config_file)
        yield MiseEnvSession(mise_bin, tuple(cfg.options.get("tools", ())), extra)
