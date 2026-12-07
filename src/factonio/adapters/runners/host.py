"""The ``host`` Env Runner: target-repository commands run directly on the host (the default runtime)."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any, Collection, Iterator, Mapping, Optional, Sequence, Union

from ...foundation.git_cli import minimal_subprocess_env, run_process_captured
from ...foundation.ports import EnvCommandResult, EnvRunnerConfig, EnvSession
from .common import require_runner_mapping, result_from_dict, revalidate, validate_command, without_env

_HOST_KEYS = frozenset({"runner"})


class HostEnvSession:
    runner_id = "host"

    def run(
        self, command: Union[str, Sequence[str]], *, cwd: Path, timeout: Union[int, float],
        env: Optional[Mapping[str, str]] = None, unset_env: Collection[str] = (),
    ) -> EnvCommandResult:
        """Run ``command`` in ``cwd``; ``env=None`` means `git_cli.minimal_subprocess_env()`. The child gets exactly
        ``env``, so leaving out each ``unset_env`` name unsets it."""
        checked = validate_command(command)
        child_env = without_env(minimal_subprocess_env() if env is None else env, unset_env)
        return result_from_dict(run_process_captured(checked, cwd, timeout, child_env), command)


class HostEnvRunner:
    id = "host"

    def validate_config(self, raw: Mapping[str, Any]) -> EnvRunnerConfig:
        """Exactly ``{"runner": "host"}``."""
        require_runner_mapping(raw, self.id, _HOST_KEYS)
        return EnvRunnerConfig(self.id)

    @contextlib.contextmanager
    def open_session(self, repo_root: Path, config: EnvRunnerConfig) -> Iterator[EnvSession]:
        revalidate(self, config)
        yield HostEnvSession()
