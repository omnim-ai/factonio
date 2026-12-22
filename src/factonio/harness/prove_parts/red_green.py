"""Red-before-green proof support: the base-ref clone with the PR's test files overlaid, its approved setup
and the fail-closed refusals (unapproved, loosened or invalid base harness).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional

from ...foundation.ports import EnvSession
from ..approval import require_harness_approved, resolve_approval_key
from ..loosening_parts.committed_state import committed_text
from ..mechanical_verify import setup_index_listing, setup_mutation_error
from ..runtime import run_setup_steps, private_clone_setup_error, private_clone_snapshot
from ..runtime_parts.env_sessions import active_runtime, resolve_runtime_config, runtime_runner, session_command
from ..runtime_parts.harness_files import committed_plan_errors
from ..runtime_parts.setup_approval import execution_approval_kwargs
from ..runtime_parts.fs_primitives import facade, is_real_file_under
from ..runtime_parts.git_repo import is_git_repo_path, resolve_commit, resolve_repo
from ..runtime_parts.cache_env import snapshot_cache_env
from ..schema import (
    DEFAULT_SETUP_TIMEOUT, ENV_EXIT_CODES, HARNESS_DIR_NAME, HARNESS_JSON_NAME, VERIFY_MD_NAME, is_str_list,
    normalize_setup_receipt, normalize_setup_steps, unnormalized_repo_glob, validate_ref, setup_command_errors,
    schema_version_errors, version_key_errors, DuplicateHookKeyError, V5_SCHEMA_VERSION,
    reject_duplicate_hook_keys,
)


def validate_test_files(root: Path, test_files: Any) -> list[str]:
    if test_files is None:
        return []
    if not is_str_list(test_files, non_empty_items=True):
        raise ValueError(f"test_files must be a list of repo-relative file paths; got {test_files!r}")
    out: list[str] = []
    for raw in test_files:
        rel = raw.strip()
        if unnormalized_repo_glob(rel) or rel.endswith("/") or any(ch in rel for ch in "*?["):
            raise ValueError(f"test file {raw!r} must be a normalized repo-relative path (no globs, '.', '..')")
        if rel == ".git" or rel.startswith(".git/"):
            raise ValueError(f"test file {rel!r} must not be git metadata (.git)")
        if not is_real_file_under(root, rel):
            raise ValueError(f"test file {rel!r} must be a regular file in the checkout (no symlinks)")
        if rel not in out:
            out.append(rel)
    return out


def overlay_test_files(root: Path, worktree: Path, rels: list[str]) -> None:
    """Copy each validated test file from the checkout into the throwaway worktree, never through a symlink."""
    for rel in rels:
        dst = worktree
        for comp in rel.split("/")[:-1]:
            dst = dst / comp
            if dst.is_symlink() or (dst.exists() and not dst.is_dir()):
                raise ValueError(f"cannot overlay {rel!r}: {dst.relative_to(worktree)} is not a real directory at base")
            dst.mkdir(exist_ok=True)
        dst = dst / rel.rsplit("/", 1)[-1]
        if dst.is_symlink() or (dst.exists() and not dst.is_file()):
            raise ValueError(f"cannot overlay {rel!r}: the base has a non-regular file there")
        facade().shutil.copyfile(root / rel, dst)
        facade().shutil.copymode(root / rel, dst)


def red_failure_error(res: dict[str, Any]) -> Optional[str]:
    """Why a base-ref run is no red proof (it passed, timed out or could not run), else None."""
    code = res["exit_code"]
    if res["timed_out"]:
        return "the command timed out at the base (no real failure observed)"
    if code is None or code in ENV_EXIT_CODES:
        return f"the command could not run at the base (exit {code})"
    if code == 0:
        return "the command already passes at the base: the test does not prove the change"
    return None


def red_setup_plan(root: Path, base_sha: str) -> Optional[dict[str, Any]]:
    """The base commit's own committed harness setup and runtime (``{manifest, snapshot, steps, timeout, cache_env,
    legacy}``) `prove_red_before_green` runs in the base worktree before the command, or ``None`` when ``base_sha``
    commits no harness.json, or neither setup nor a non-``host`` runtime; ``ValueError`` (fail closed) on an
    unreadable, non-object or invalid committed setup or runtime."""
    try:
        text = committed_text(root, base_sha, f"{HARNESS_DIR_NAME}/{HARNESS_JSON_NAME}", strict=True)
        md_text = committed_text(root, base_sha, f"{HARNESS_DIR_NAME}/{VERIFY_MD_NAME}", strict=True)
    except OSError as exc:
        raise ValueError(f"prove-red cannot read the base harness: {exc}") from exc
    if text is None:
        return None
    try:
        manifest = json.loads(text, object_pairs_hook=reject_duplicate_hook_keys)
    except DuplicateHookKeyError as exc:
        raise ValueError(f"prove-red refuses a base harness with an invalid hook plan: harness.json {exc}") from exc
    except (ValueError, RecursionError):
        manifest = None
    if not isinstance(manifest, dict):
        raise ValueError("prove-red refuses a base harness.json that is not a JSON object")
    errors = schema_version_errors(manifest.get("schema_version")) + setup_command_errors(manifest) \
        + version_key_errors(manifest)
    if errors:
        raise ValueError(f"prove-red refuses a base harness with invalid setup fields: {'; '.join(errors)}")
    steps = normalize_setup_steps(manifest)
    if not steps and resolve_runtime_config(manifest).runner == "host":
        return None
    return {"manifest": manifest, "snapshot": (manifest, md_text), "steps": steps,
            "timeout": manifest.get("setup_timeout", DEFAULT_SETUP_TIMEOUT),
            **snapshot_cache_env(manifest), "legacy": "setup_steps" not in manifest}


def red_plan_invalid(plan: Optional[dict[str, Any]]) -> Optional[str]:
    """Why the base's schema-v5 ``plan`` may not run its setup, else None: its complete hook plan (verify.md hook lines
    included) is invalid (`committed_plan_errors`). Older schema versions keep the permissive prove-red checks."""
    if plan is None or plan["manifest"]["schema_version"] != V5_SCHEMA_VERSION:
        return None
    errors = committed_plan_errors(*plan["snapshot"])
    return f"prove-red refuses a base harness with an invalid hook plan: {'; '.join(errors)}" if errors else None


def red_setup_unapproved(repo_spec: str, root: Path, plan: Optional[dict[str, Any]]) -> Optional[str]:
    """Why the owner has not approved the base's setup ``plan`` (its committed harness, steps, ``cache_env`` and
    ``runtime``), else None."""
    if plan is None:
        return None
    verdict = require_harness_approved(root, approval_key=resolve_approval_key(repo_spec), snapshot=plan["snapshot"],
                                       **execution_approval_kwargs(plan["manifest"], plan["steps"]))
    return None if verdict["approved"] else str(verdict["error"])


def red_runtime_loosened(root: Path, ref: str, base_sha: str, head_manifest: Any,
                         plan: Optional[dict[str, Any]]) -> Optional[str]:
    """Why the live harness gate is loosened vs the immutable ``base_sha`` that ``ref`` resolved to (host-side
    `detect_harness_gate_loosening`, e.g. a changed ``runtime``; ``ref`` only names it in messages) when the head or
    base side would open a non-``host`` runner session, else None: a loosened gate opens no session (an uncomparable
    one fails closed too)."""
    base_runner = runtime_runner(plan["manifest"]) if plan else "host"
    if runtime_runner(head_manifest) == "host" and base_runner == "host":
        return None
    try:
        gate = facade().detect_harness_gate_loosening(root, base_sha)
    except (ValueError, OSError) as exc:
        return f"prove-red could not compare the harness gate against {ref}, so no runtime session opened: {exc}"
    if not gate["loosened"]:
        return None
    findings = "; ".join(str(f) for f in gate.get("findings") or []) or "loosened"
    return f"prove-red refuses to open a runtime session: the harness gate is loosened vs {ref} ({findings})"


def red_head_unapproved(repo_spec: str, root: Path, manifest: Any) -> Optional[str]:
    """Why the owner has not approved the non-``host`` runtime the live ``manifest`` runs the head command under,
    else None (a ``host`` runtime needs no approval)."""
    if resolve_runtime_config(manifest).runner == "host":
        return None
    verdict = require_harness_approved(root, approval_key=resolve_approval_key(repo_spec),
                                       runtime=active_runtime(manifest))
    return None if verdict["approved"] else str(verdict["error"])


def run_red_setup(wt: Path, base_sha: str, plan: Optional[dict[str, Any]], result: dict[str, Any],
                  session: Optional[EnvSession] = None, approval_key: Optional[str] = None) -> bool:
    """Run the approved base setup ``plan`` in the pristine base worktree ``wt`` (before the test files are
    overlaid, in ``session``); a setup failure, or a setup that changed a tracked file, the index, ``HEAD``, the
    harness or the clone's `private_clone_snapshot` (e.g. planted a ref), is recorded as an error (never as a red proof) and returns False so the command is not run at the base."""
    if plan is None or not plan["steps"]:
        return True
    before = private_clone_snapshot(wt)
    index_before = setup_index_listing(wt)
    res = run_setup_steps(wt, plan["steps"], plan["timeout"], cache_env=plan["cache_env"], legacy=plan["legacy"],
                          runner_session=session, approval_key=approval_key,
                          cache_env_opt_outs=plan["cache_env_opt_outs"], slotted_cache_env=plan["slotted_cache_env"])
    if res["ok"]:
        why = (setup_mutation_error(wt, base_sha, index_before, ((str(wt), os.path.realpath(wt)), ()))
               or private_clone_setup_error(wt, before))
        res = {**res, "status": "fail", "ok": False} if why else res
    else:
        why = res["error"] or ("timed out" if res["timed_out"] else f"exited with code {res['exit_code']}")
    result["setup"] = normalize_setup_receipt(res)
    if why is None:
        return True
    label = res["label"] or ("setup_command" if plan["legacy"] else "setup_steps")
    result["errors"].append(f"setup failed at the base ({label}: {why}): a setup failure is no red proof")
    return False


def resolve_red_base(repo_spec: str, base_ref: str) -> tuple[dict[str, Any], Path, str, str]:
    """``(target, root, ref, base_sha)`` for a git checkout whose ``base_ref`` resolves to a commit, else ``ValueError``."""
    target = resolve_repo(repo_spec)
    root: Path = target["path"]
    if not is_git_repo_path(root):
        raise ValueError(f"{root} is not a git repository")
    ref = validate_ref(base_ref)
    base_sha = resolve_commit(root, ref)
    if not base_sha:
        raise ValueError(f"base_ref {ref!r} does not resolve to a commit in {root}")
    return target, root, ref, base_sha


def run_base_in_clone(
    root: Path, wt: Path, base: tuple[str, str], plan: Optional[dict[str, Any]], rels: list[str], cmd: list[str],
    timeout: int, result: dict[str, Any], session: Optional[EnvSession] = None,
) -> None:
    """Run the approved base setup, overlay ``rels`` and the command in clone ``wt`` (in ``session``); record the red
    verdict. ``base`` is ``(pinned_ref, base_sha)``: a pin that no longer resolves to ``base_sha`` on the host after
    startup and setup runs no base command."""
    pinned, base_sha = base
    base_res = None
    if run_red_setup(wt, base_sha, plan, result, session, resolve_approval_key(root)):  # the checkout's cache root
        if resolve_commit(wt, pinned) != base_sha:
            result["errors"].append(f"the pinned base ref {pinned!r} no longer resolves to {base_sha[:12]} after "
                                    "startup and setup: no red proof")
            return
        overlay_test_files(root, wt, rels)
        base_res = session_command(session, cmd, wt, timeout)
    result["base_result"] = base_res
    error = red_failure_error(base_res) if base_res is not None else None
    if error:
        result["errors"].append(error)
