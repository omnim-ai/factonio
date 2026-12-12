"""The opt-in ``devcontainer`` Env Runner: one Dev Container per session, started with ``devcontainer up`` and
always removed on exit. Host-side lifecycle hooks (``initializeCommand``) are refused before anything spawns."""

from __future__ import annotations

import contextlib
import json
import os
import posixpath
import re
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Collection, Iterator, Mapping, Optional, Sequence, Union

from ...foundation.git_cli import minimal_subprocess_env, run_command, run_process_captured
from ...foundation.ports import (
    JOURNEY_CONTRACTS_ENV, QUARANTINED_TESTS_ENV, EnvCommandResult, EnvRunnerConfig, EnvRunnerError, EnvSession,
)
from ...foundation.validators import validate_cache_env_key, validate_container_abs_path, validate_runner_rel_path
from .common import (
    ENV_NAME_RE,
    read_confined_file,
    real_root,
    require_runner_mapping,
    result_from_dict,
    revalidate,
    strip_jsonc,
    unset_env_argv,
    validate_command,
    which_binary,
    without_env,
)

DEFAULT_CONFIG_PATH = ".devcontainer/devcontainer.json"
UP_TIMEOUT_S = 1800
TEARDOWN_TIMEOUT_S = 120
CD_AND_EXEC = 'cd "$1" && shift && exec "$@"'
_CACHE_ROOT_RE = re.compile(r"factonio-cache-[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_KEYS = frozenset({"runner", "config_path", "workspace_folder"})
# The only variables copied into the container: these names, `FACTONIO_*` hook controls and safe cache variables
# confined by `_is_container_cache_path` (see `container_env`).
_FORWARD_NAMES = frozenset({"CI", "NO_COLOR", "PYTHONDONTWRITEBYTECODE"})
# Container-engine selection the host-side `devcontainer` CLI needs on top of `minimal_subprocess_env()`.
_ENGINE_ENV = ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "DOCKER_CERT_PATH", "DOCKER_TLS_VERIFY",
               "CONTAINER_HOST", "CONTAINER_CONNECTION")


def load_devcontainer_config(root: Path, rel: str) -> dict[str, Any]:
    """The parsed JSONC object at ``root/rel`` (confined, non-symlinked, bounded); `EnvRunnerError` when it is
    unreadable, malformed, not an object, or declares the host-side ``initializeCommand`` hook (any value)."""
    raw = read_confined_file(root, rel)
    try:
        parsed = json.loads(strip_jsonc(raw.decode("utf-8")))
    except ValueError as exc:  # UnicodeDecodeError and json.JSONDecodeError are ValueErrors
        raise EnvRunnerError(f"{rel} is not valid JSONC: {exc}") from None
    if not isinstance(parsed, dict):
        raise EnvRunnerError(f"{rel} must contain a JSON object")
    if "initializeCommand" in parsed:
        raise EnvRunnerError(f"{rel} declares initializeCommand, which would run on the host; remove it to use "
                             "the devcontainer runtime")
    return parsed


def _safe_cache_key(key: str) -> bool:
    try:
        validate_cache_env_key(key)
    except ValueError:
        return False
    return True


def _is_container_cache_path(value: str) -> bool:
    """True only for a normalized absolute POSIX path at or beneath ``/tmp/factonio-cache-<id>``."""
    try:
        validate_container_abs_path(value, "cache path")
    except ValueError:
        return False
    segments = value.split("/")
    return len(segments) >= 3 and segments[1] == "tmp" and _CACHE_ROOT_RE.fullmatch(segments[2]) is not None


def _is_test_id_array(value: str) -> bool:
    """True only for a JSON array of control-character-free strings: test ids are data, not paths."""
    try:
        parsed = json.loads(value)
    except ValueError:
        return False
    return isinstance(parsed, list) and all(isinstance(i, str) and not _CONTROL_RE.search(i) for i in parsed)


def _is_object_array(value: str) -> bool:
    """True only for a JSON array of objects (journey contracts are data, not paths)."""
    try:
        parsed = json.loads(value)
    except ValueError:
        return False
    return isinstance(parsed, list) and all(isinstance(i, dict) for i in parsed)


def _forwardable(key: str, value: str) -> bool:
    if ENV_NAME_RE.fullmatch(key) is None or not isinstance(value, str) or _CONTROL_RE.search(value):
        return False
    if key == QUARANTINED_TESTS_ENV:
        return _is_test_id_array(value)
    if key == JOURNEY_CONTRACTS_ENV:
        return _is_object_array(value)
    control = key in _FORWARD_NAMES or key.startswith("FACTONIO_")
    if value.startswith("/"):
        return _is_container_cache_path(value) and (control or _safe_cache_key(key))
    return control and ".." not in value.split("/")


def container_env(env: Mapping[str, str]) -> dict[str, str]:
    """The entries of ``env`` safe to set inside the container: control-character-free `_FORWARD_NAMES` and
    ``FACTONIO_*`` values that are relative without ``..`` segments, plus those names and safe cache variables whose
    absolute values satisfy `_is_container_cache_path`; `QUARANTINED_TESTS_ENV` only as a JSON array of strings and
    `JOURNEY_CONTRACTS_ENV` only as a JSON array of objects."""
    return {k: v for k, v in env.items() if _forwardable(k, v)}


def _engine_env() -> dict[str, str]:
    """`minimal_subprocess_env()` plus the container-engine selection variables (`_ENGINE_ENV`) for the host CLI."""
    return minimal_subprocess_env({k: os.environ[k] for k in _ENGINE_ENV if k in os.environ})


@dataclass(frozen=True)
class _Container:
    cli: str
    engine: str
    root: Path
    config: Path
    session_id: str

    def target_args(self) -> list[str]:
        return ["--workspace-folder", str(self.root), "--config", str(self.config),
                "--id-label", f"factonio.session={self.session_id}", "--docker-path", self.engine]


def _parse_up(stdout: str) -> dict[str, Any]:
    for line in reversed(stdout.strip().splitlines()):
        with contextlib.suppress(ValueError):
            parsed = json.loads(line)
            if isinstance(parsed, dict):
                return parsed
    return {}


def _workspace(reported: Any, configured: Optional[str]) -> str:
    try:
        return validate_container_abs_path(reported, "remoteWorkspaceFolder")
    except ValueError:
        if configured is None:
            raise EnvRunnerError("devcontainer up reported no usable remoteWorkspaceFolder; set "
                                 "runtime.workspace_folder") from None
        return configured


class DevcontainerEnvSession:
    runner_id = "devcontainer"

    def __init__(self, container: _Container, workspace: str, *, cd_root: bool = False) -> None:
        self.container = container
        self.workspace = workspace
        self.cd_root = cd_root  # the CLI starts in its own folder, so a configured fallback needs an explicit cd

    def container_cwd(self, cwd: Path) -> str:
        """``cwd`` mapped into the container workspace; `EnvRunnerError` when it is outside the repository."""
        try:
            rel = real_root(cwd).relative_to(self.container.root).as_posix()
        except ValueError:
            raise EnvRunnerError("devcontainer commands must run inside the repository checkout") from None
        return self.workspace if rel == "." else posixpath.join(self.workspace, rel)

    def argv(self, command: Union[str, list[str]], cwd: Path, env: Mapping[str, str], *,
             unset_env: Collection[str] = ()) -> list[str]:
        """The host ``devcontainer exec`` argv; each ``unset_env`` name is unset (`unset_env_argv`) right before
        ``command`` runs, so a ``containerEnv`` or image ``ENV`` value never reaches it."""
        inner = unset_env_argv(["sh", "-c", command] if isinstance(command, str) else command, unset_env)
        target = self.container_cwd(cwd)
        if target != self.workspace or self.cd_root:
            inner = ["sh", "-c", CD_AND_EXEC, "_", target, *inner]
        remote_env = [arg for k, v in container_env(without_env(env, unset_env)).items()
                      for arg in ("--remote-env", f"{k}={v}")]
        return [self.container.cli, "exec", *self.container.target_args(), *remote_env, *inner]

    def run(
        self, command: Union[str, Sequence[str]], *, cwd: Path, timeout: Union[int, float],
        env: Optional[Mapping[str, str]] = None, unset_env: Collection[str] = (),
    ) -> EnvCommandResult:
        """Run ``command`` inside the session container (``shell=False`` on the host)."""
        argv = self.argv(validate_command(command), cwd, minimal_subprocess_env() if env is None else env,
                         unset_env=unset_env)
        raw = run_process_captured(argv, self.container.root, timeout, _engine_env())
        return result_from_dict(raw, command)


def _up(container: _Container) -> tuple[Optional[str], dict[str, Any]]:
    raw = run_process_captured([container.cli, "up", *container.target_args()], container.root, UP_TIMEOUT_S,
                               _engine_env(), max_output_chars=65536)
    parsed = _parse_up(raw["stdout"])
    container_id = parsed.get("containerId")
    return (container_id if isinstance(container_id, str) and container_id else None), {**parsed, "ok": raw["ok"]}


def _engine(container: _Container, args: list[str], action: str) -> str:
    """The engine's stdout for ``args``; `EnvRunnerError` (without its output) on any nonzero exit, including the
    ``128`` `run_command` reports for a spawn failure or timeout, so teardown is never silently unconfirmed."""
    proc = run_command([container.engine, *args], timeout=TEARDOWN_TIMEOUT_S, capture_errors=True, env=_engine_env())
    if proc.returncode != 0:
        raise EnvRunnerError(f"devcontainer teardown could not {action} (exit {proc.returncode}); the session "
                             f"container labelled factonio.session={container.session_id} may still be running")
    return proc.stdout


def _remove(container: _Container, container_id: Optional[str]) -> None:
    """Force-remove the session container, by id or else by its ``factonio.session`` label."""
    label = f"label=factonio.session={container.session_id}"
    ids = [container_id] if container_id else _engine(container, ["ps", "-aq", "--filter", label],
                                                      "look up the session container").split()
    if ids:
        _engine(container, ["rm", "-f", *ids], "remove the session container")


class DevcontainerEnvRunner:
    id = "devcontainer"

    def validate_config(self, raw: Mapping[str, Any]) -> EnvRunnerConfig:
        """``{"runner": "devcontainer"}`` plus an optional ``config_path`` (repository-relative ``.json``) and
        ``workspace_folder`` (absolute container path)."""
        require_runner_mapping(raw, self.id, _KEYS)
        options: dict[str, Any] = {}
        if "config_path" in raw:
            options["config_path"] = validate_runner_rel_path(raw["config_path"], "runtime.config_path",
                                                              allowed_suffixes=(".json",))
        if "workspace_folder" in raw:
            options["workspace_folder"] = validate_container_abs_path(raw["workspace_folder"],
                                                                      "runtime.workspace_folder")
        return EnvRunnerConfig(self.id, options)

    def _container(self, repo_root: Path, cfg: EnvRunnerConfig) -> _Container:
        cli = which_binary("devcontainer")
        engine = which_binary("docker") or which_binary("podman")
        if cli is None:
            raise EnvRunnerError("the devcontainer runtime needs the `devcontainer` CLI on PATH")
        if engine is None:
            raise EnvRunnerError("the devcontainer runtime needs a container engine (`docker` or `podman`) on PATH")
        root = real_root(repo_root)
        rel = cfg.options.get("config_path", DEFAULT_CONFIG_PATH)
        load_devcontainer_config(root, rel)
        return _Container(cli, engine, root, root / rel, secrets.token_hex(8))

    @contextlib.contextmanager
    def open_session(self, repo_root: Path, config: EnvRunnerConfig) -> Iterator[EnvSession]:
        """Validate, start one labelled container, yield its session, and always remove the container (also after a
        failed or interrupted ``devcontainer up``). Unconfirmed removal raises `EnvRunnerError`, chained from the
        session's own exception when there was one."""
        cfg = revalidate(self, config)
        container = self._container(repo_root, cfg)
        container_id: Optional[str] = None
        try:
            container_id, up = _up(container)
            if not up["ok"] or container_id is None or up.get("outcome", "success") != "success":
                raise EnvRunnerError("devcontainer up failed or reported no containerId")
            reported = up.get("remoteWorkspaceFolder")
            workspace = _workspace(reported, cfg.options.get("workspace_folder"))
            yield DevcontainerEnvSession(container, workspace, cd_root=workspace != reported)
        except BaseException as primary:
            try:
                _remove(container, container_id)
            except EnvRunnerError as cleanup:
                raise cleanup from primary
            raise
        _remove(container, container_id)
