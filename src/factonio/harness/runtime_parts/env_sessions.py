"""Env-runner sessions of the harness runtime: the active ``runtime`` config, session commands and the
``cache_env`` each session resolves (host directories or container paths).
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Collection, Mapping, Optional

from ...foundation.ports import EnvRunnerConfig, EnvRunnerError, EnvSession
from ...foundation.registries import validate_runtime_config
from ..schema import (
    HARNESS_DIR_NAME, CONTAINER_CACHE_PREFIX, is_v3_plus_manifest, resolve_container_cache_env, validate_manifest,
)
from .fs_primitives import facade, is_real_dir_under
from .harness_files import discover_harness_dir
from .cache_env import resolve_cache_env, revalidate_cache_root


HOST_RUNTIME: Mapping[str, str] = {"runner": "host"}


CONTAINER_RUNNER = "devcontainer"


def active_runtime(manifest: Any) -> Any:
    """The raw ``runtime`` a schema-v3+ ``manifest`` declares (its owner-approval identity), else ``None``."""
    return manifest.get("runtime") if is_v3_plus_manifest(manifest) else None


def resolve_runtime_config(manifest: Any) -> EnvRunnerConfig:
    """The validated `EnvRunnerConfig` ``manifest`` runs under: ``host`` for a non-v3 manifest or an omitted
    ``runtime``, else `registries.validate_runtime_config` of the declared one (``ValueError`` when invalid)."""
    if not is_v3_plus_manifest(manifest) or "runtime" not in manifest:
        return validate_runtime_config(HOST_RUNTIME)
    return validate_runtime_config(manifest["runtime"])


def runtime_runner(manifest: Any) -> Optional[str]:
    """The runner id `resolve_runtime_config` gives ``manifest``, ``None`` for an invalid runtime (opening it fails
    closed)."""
    try:
        return resolve_runtime_config(manifest).runner
    except ValueError:
        return None


STARTUP_MUTATION_ERROR = (f"the runtime session startup modified tracked files, the git index, HEAD, a git ref or other "
                          f"git metadata, or {HARNESS_DIR_NAME}/ (e.g. a devcontainer lifecycle command), or the checkout "
                          "could not be snapshotted around it")


SESSION_FAILED_ERROR = "Harness runtime session failed ({}); nothing ran after the failure"


def owned_session_failure(exc: EnvRunnerError, runner_session: Optional[EnvSession]) -> str:
    """The fail-closed `SESSION_FAILED_ERROR` of ``exc`` from a session the callee opened itself
    (`runner_session_scope`); one raised in the caller's ``runner_session`` propagates to that session's opener."""
    if runner_session is not None:
        raise exc
    return SESSION_FAILED_ERROR.format(exc)


def runner_preflight_error(repo_root: Path, manifest: Any, base_ref: Optional[str] = None) -> Optional[str]:
    """Why a non-``host`` session of ``manifest`` must not open in ``repo_root`` (host-side, before any runner
    starts), else None: a corrupt, unreadable or schema-invalid harness (`discover_harness`, `validate_manifest`), or
    a harness gate loosened vs ``base_ref`` (default ``HEAD``: uncommitted edits such as ``optional: true``) or not
    comparable against it. A ``host`` runtime needs no preflight."""
    if runtime_runner(manifest) == "host":
        return None
    info = discover_harness_dir(repo_root)
    problems = [str(e) for e in (info["manifest_error"], info["schema_error"]) if e]
    problems += validate_manifest(manifest) if isinstance(manifest, dict) else ["harness.json is not a JSON object"]
    if problems:
        return f"harness.json is invalid ({'; '.join(problems)})"
    try:
        gate = facade().detect_harness_gate_loosening(repo_root, base_ref)
    except (ValueError, OSError) as exc:
        return f"could not compare the harness gate against {base_ref or 'HEAD'} ({exc})"
    if gate["loosened"]:
        return f"the harness gate is loosened vs {base_ref or 'HEAD'} ({'; '.join(map(str, gate['findings']))})"
    return None


PREFLIGHT_ERROR = "the host-side preflight refused to open it: {}"


def session_command(session: Optional[EnvSession], command: Any, cwd: Path, timeout: int | float,
                    env: Optional[dict[str, str]] = None, unset_env: Collection[str] = ()) -> dict[str, Any]:
    """The Harness command-result dict of ``command`` run in ``session`` with every ``unset_env`` name unset.
    ``host`` (and no session) runs through the patchable `_run_command` seam (`run_command_default`: the same
    `git_cli.run_process_captured` the host session uses) with exactly ``env``, which must leave those names out;
    every other runner through its `EnvSession.run`, which also unsets them inside the runtime."""
    if session is None or session.runner_id == "host":
        return facade()._run_command(*((command, cwd, timeout) if env is None else (command, cwd, timeout, env)))
    return session.run(command, cwd=cwd, timeout=timeout, env=env, unset_env=unset_env).to_dict()


def is_container_session(session: Optional[EnvSession]) -> bool:
    return session is not None and session.runner_id == CONTAINER_RUNNER


def container_cache_dir(host_cache_dir: str) -> str:
    """The container-side ``/tmp/factonio-cache-<id>`` standing in for the (unmounted) host ``host_cache_dir``."""
    return CONTAINER_CACHE_PREFIX + hashlib.sha256(os.fsencode(host_cache_dir)).hexdigest()[:16]


CONTAINER_MKDIR_TIMEOUT_S = 60


def session_cache_env(session: Optional[EnvSession], cache_env: Mapping[str, str], cache_dir: str,
                      cwd: Path) -> dict[str, str]:
    """`resolve_cache_env` below the host ``cache_dir`` (creating each directory), or for a container session
    `resolve_container_cache_env` below ``cache_dir`` (already a container path, `container_cache_dir`), each
    directory created inside the container (``mkdir -p`` run in ``session`` from ``cwd``; `EnvRunnerError` when that
    fails)."""
    if session is None or not is_container_session(session):
        return resolve_cache_env(cache_env, cache_dir)
    resolved = resolve_container_cache_env(cache_env, cache_dir)
    dirs = sorted(set(resolved.values()))
    if dirs:
        made = session.run(["mkdir", "-p", "--", *dirs], cwd=cwd, timeout=CONTAINER_MKDIR_TIMEOUT_S)
        if not made.ok:
            raise EnvRunnerError(f"could not create the cache_env directories in the container (exit {made.exit_code})")
    return resolved


def cache_env_vars(session: Optional[EnvSession], cache_env: Optional[Mapping[str, str]], cache_root: Optional[str],
                   cwd: Path) -> dict[str, str]:
    """`session_cache_env` of ``cache_env`` below ``cache_root`` (its `container_cache_dir` in a container
    session) once `revalidate_cache_root`; ``{}`` without either."""
    if not cache_env or cache_root is None:
        return {}
    revalidate_cache_root(cache_root)
    cache_dir = container_cache_dir(cache_root) if is_container_session(session) else cache_root
    return session_cache_env(session, cache_env, cache_dir, cwd)


def setup_step(root: Path, idx: int, step: Mapping[str, Any], remaining: float, env: dict[str, str],
                session: Optional[EnvSession], opt_outs: Collection[str]) -> tuple[dict[str, Any], Optional[str]]:
    """``(command result, precondition error)`` of one setup step; nothing runs when the wall budget is spent or
    its ``cwd`` is not a real directory below ``root``."""
    skipped = {"exit_code": None, "ok": False, "timed_out": remaining <= 0, "stdout": "", "stderr": ""}
    if remaining <= 0:
        return skipped, f"setup_steps[{idx}] did not start: the setup_timeout budget is exhausted"
    if not is_real_dir_under(root, step["cwd"]):
        return skipped, f"setup_steps[{idx}].cwd is not a real directory in the checkout (missing or a symlink)"
    return session_command(session, list(step["argv"]), root / step["cwd"], remaining, env, opt_outs), None
