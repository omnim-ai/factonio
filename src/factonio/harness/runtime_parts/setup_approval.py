"""Owner-approval facts of a setup run: the `require_harness_approved` keywords covering setup and its
environment, why a standalone setup must not run (`STANDALONE_SETUP_ERROR`), and the owner-approved checkout or
Worktree `harness env` / `harness setup` serve.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ..approval import (
    HarnessApprovalError, dep_cache_identity, enforce_harness_approval, find_worktree_owner, require_harness_approved,
)
from ..schema import is_v3_plus_manifest, normalize_setup_steps, validate_manifest
from .harness_files import discover_harness_dir
from .cache_env import effective_stack_metadata
from .env_sessions import active_runtime


def execution_approval_kwargs(manifest: Any, steps: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The `require_harness_approved` keywords covering setup and its environment: a v2 ``setup_command`` argv, or
    for schema v3 the ``setup_steps`` plus the ``cache_env`` / ``runtime`` every setup step and hook runs under and
    the `dep_cache_identity` that decides which steps are served from a snapshot."""
    if not is_v3_plus_manifest(manifest):
        return {"setup_command": steps[0]["argv"]} if steps else {}
    return {"setup_steps": [dict(s) for s in steps] or None, "cache_env": manifest.get("cache_env"),
            "runtime": active_runtime(manifest), "dep_cache": dep_cache_identity(manifest)}


STANDALONE_SETUP_ERROR = "setup did not run: {}"


def standalone_setup_refusal(root: Path, manifest: Any, steps: Sequence[Mapping[str, Any]],
                             cache_env: Optional[Mapping[str, str]], approval: tuple[Optional[str], Any]
                             ) -> Optional[str]:
    """Why standalone ``steps`` must not run in ``root`` (host-side, before any session opens), else None: no valid
    manifest, ``steps`` / ``cache_env`` other than the manifest's own setup and effective ``cache_env``, or no owner
    approval of them and the active ``runtime`` (``approval`` is ``(approval_key, verdict)``)."""
    problems = validate_manifest(manifest) if isinstance(manifest, dict) else ["no valid harness.json was found"]
    if problems:
        return f"harness.json is invalid ({'; '.join(problems)})"
    if [{"cwd": s.get("cwd"), "argv": list(s.get("argv") or [])} for s in steps] != normalize_setup_steps(manifest):
        return "the setup steps are not the harness manifest's own"
    if cache_env is not None and dict(cache_env) != effective_stack_metadata(manifest)["cache_env"]:
        return "cache_env is not the harness manifest's effective cache_env"
    try:
        enforce_harness_approval(root, approval=approval[1], approval_key=approval[0],
                                 **execution_approval_kwargs(manifest, steps))
    except HarnessApprovalError as exc:
        return str(exc)
    return None


def refused_setup(why: str, legacy: bool, started: float) -> dict[str, Any]:
    """The failed setup result of a refusal (`STANDALONE_SETUP_ERROR` of ``why``) where nothing ran."""
    # ``ran: True`` so `normalize_setup_receipt` reads the refusal as a failure, never as a skipped setup
    return {"ran": True, "ok": False, "status": "fail", "exit_code": None, "timed_out": False,
            "label": "setup_command" if legacy else "setup_steps", "error": STANDALONE_SETUP_ERROR.format(why),
            "stdout": "", "stderr": "", "duration_s": round(time.monotonic() - started, 3)}


def owned_worktree(path: str | Path) -> dict[str, Any]:
    """``{entry, root, approval_key, manifest, steps}`` of a registered checkout or one of its listed Worktrees
    (`find_worktree_owner`) once its valid `.factonio/` setup, ``cache_env`` and ``runtime`` match the owner approval
    of ``repo:<slug>`` (never a ``path:`` key); ``ValueError`` (naming `hermes factonio harness approve <slug>` when
    unapproved) otherwise. Read-only: no approval is created, changed or revoked."""
    entry, root = find_worktree_owner(path)
    key = f"repo:{entry['slug']}"
    info = discover_harness_dir(root)
    manifest = info["manifest"]
    problems = [info["manifest_error"]] if info["unreadable"] or info["manifest_error"] else \
        validate_manifest(manifest) if isinstance(manifest, dict) else []
    if problems:
        raise ValueError(f"harness.json is invalid ({'; '.join(map(str, problems))}); nothing was run")
    steps = normalize_setup_steps(manifest) if isinstance(manifest, dict) else []
    verdict = require_harness_approved(root, approval_key=key, snapshot=(manifest, info.get("verify_md_text")),
                                       **execution_approval_kwargs(manifest, steps))
    if verdict["approved"] is not True:
        raise ValueError(verdict["error"])
    return {"entry": entry, "root": root, "approval_key": key, "manifest": manifest, "steps": steps}


def owned_label(owned: Mapping[str, Any]) -> str:
    return str(owned["entry"].get("repo") or owned["entry"]["slug"])
