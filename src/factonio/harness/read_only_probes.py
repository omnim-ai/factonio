"""Read-only probes: `read_only` feature commands must leave the repository untouched."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Collection, Mapping, Optional

from ..foundation.ports import EnvRunnerError, EnvSession
from .approval import enforce_harness_approval
from .runtime import (
    cache_env_vars,
    cache_root_scope,
    discover_harness,
    effective_cache_env_opt_outs,
    effective_stack_metadata,
    execution_approval_kwargs,
    facade,
    is_git_repo_path,
    minimal_subprocess_env,
    owned_session_failure,
    path_fingerprint,
    runner_session_scope,
    session_command,
    without_opt_outs,
)
from .schema import DEFAULT_HOOK_TIMEOUT, MAX_SCAN_FILES, any_match, could_prefix_match, str_feature_map, str_list


def watched_files(root: Path, globs: list[str]) -> tuple[set[str], bool]:
    """Live paths matching ``watch_paths`` (one `os.walk(followlinks=False)` pruned to reachable directories);
    the flag is True past `_MAX_LIVE_SCAN` entries or when any reachable directory cannot be listed (fail closed)."""
    found: set[str] = set()
    if not globs:
        return found, False
    seen = 0
    walk_errors: list[OSError] = []
    for dirpath, dirnames, filenames in os.walk(root, onerror=walk_errors.append, followlinks=False):
        sub = os.path.relpath(dirpath, root).replace(os.sep, "/")
        prefix = "" if sub == "." else f"{sub}/"
        seen += len(dirnames) + len(filenames)
        if seen > facade()._MAX_LIVE_SCAN:
            return found, True
        found.update(prefix + n for n in [*dirnames, *filenames] if any_match(globs, prefix + n))
        dirnames[:] = [d for d in dirnames if d != ".git" and not os.path.islink(os.path.join(dirpath, d))
                       and could_prefix_match(globs, prefix + d)]
    return found, bool(walk_errors)


def read_only_probe_files(root: Path, is_git: bool) -> tuple[list[str], bool]:
    """Every tracked + untracked non-ignored path (no `SKIP_DIRS` pruning, dangling symlinks kept); the flag is
    True when the inventory is unreadable or exceeds `MAX_SCAN_FILES` (fail closed)."""
    if is_git:
        proc = facade()._git_ro(root, ["ls-files", "-z", "--cached", "--others", "--exclude-standard"], timeout=60)
        if proc.returncode != 0:
            return [], True
        files = sorted({rel for rel in proc.stdout.split("\0") if rel})
        return files[:MAX_SCAN_FILES], len(files) > MAX_SCAN_FILES
    found: list[str] = []
    walk_errors: list[OSError] = []
    for dirpath, dirnames, filenames in os.walk(root, onerror=walk_errors.append, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        sub = os.path.relpath(dirpath, root).replace(os.sep, "/")
        prefix = "" if sub == "." else f"{sub}/"
        found.extend(prefix + n for n in [*dirnames, *filenames])
        if len(found) > MAX_SCAN_FILES:
            return sorted(found)[:MAX_SCAN_FILES], True
    return sorted(found), bool(walk_errors)


def snapshot_probe_state(root: Path, watch_paths: list[str], is_git: bool) -> dict[str, Any]:
    """Read-only snapshot: git status, the resolved git index file, and every tracked/untracked + watched file."""
    state: dict[str, Any] = {"git_status": None, "git_index": None, "files": {}, "truncated": False,
                             "inventory_truncated": False}
    if is_git:
        proc = facade()._git_ro(root, ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"], timeout=60)
        state["git_status"] = (proc.returncode, proc.stdout)
        index = facade()._git_ro(root, ["rev-parse", "--git-path", "index"]).stdout.strip()
        state["git_index"] = path_fingerprint(root / index) if index else ("unresolved",)
    watched, state["truncated"] = watched_files(root, watch_paths)
    # A capped repository inventory would leave files past the cap unhashed, so read-only probes fail closed on it too.
    inventory, state["inventory_truncated"] = read_only_probe_files(root, is_git)
    for rel in sorted({*inventory, *watched}):
        state["files"][rel] = path_fingerprint(root / rel)
    state["unreadable"] = sorted(rel for rel, fp in state["files"].items() if fp[0] == "error")
    return state


def probe_state_changes(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    changes = [label for key, label in (("git_status", "git status"), ("git_index", "git index"))
               if before[key] != after[key]]
    a, b = before["files"], after["files"]
    changes += sorted(rel for rel in {*a, *b} if a.get(rel) != b.get(rel))
    return changes


def probe_digest(res: dict[str, Any]) -> tuple[Any, ...]:
    return res["exit_code"], res["stdout_sha256"], res["stderr_sha256"]


def run_read_only_probe(root: Path, command: str, watch: list[str], is_git: bool, timeout: int,
                        session: Optional[EnvSession] = None, cache_vars: Optional[Mapping[str, str]] = None,
                        opt_outs: Collection[str] = ()) -> dict[str, Any]:
    """Run ``command`` twice (in ``session``, with the resolved ``cache_env`` ``cache_vars`` and every ``opt_outs``
    name unset) between host-side snapshots; a query must succeed, change nothing and answer identically."""
    env = without_opt_outs(minimal_subprocess_env({**(cache_vars or {}), "PYTHONDONTWRITEBYTECODE": "1"}), opt_outs)
    s0 = snapshot_probe_state(root, watch, is_git)
    r1 = session_command(session, command, root, timeout, env, opt_outs)
    s1 = snapshot_probe_state(root, watch, is_git)
    r2 = session_command(session, command, root, timeout, env, opt_outs)
    s2 = snapshot_probe_state(root, watch, is_git)
    reasons = [f"{label} {'timed out' if r['timed_out'] else 'exited ' + str(r['exit_code'])}"
               for label, r in (("run 1", r1), ("run 2", r2)) if not r["ok"]]
    changes = {"run_1": probe_state_changes(s0, s1), "run_2": probe_state_changes(s0, s2)}
    for label, changed in changes.items():
        if changed:
            reasons.append(f"{label.replace('_', ' ')} changed {', '.join(changed[:5])}")
    if any(s["truncated"] for s in (s0, s1, s2)):
        reasons.append(f"watch_paths scan exceeded {facade()._MAX_LIVE_SCAN} entries or hit an unreadable directory; "
                       "unlisted watched paths are unverifiable")
    unreadable = sorted({rel for s in (s0, s1, s2) for rel in s["unreadable"]})
    if unreadable:
        reasons.append(f"could not read {', '.join(unreadable[:5])}; unreadable paths are unverifiable")
    if any(s["inventory_truncated"] for s in (s0, s1, s2)):
        reasons.append(f"repository inventory exceeded {MAX_SCAN_FILES} files or could not be listed; "
                       "unlisted files are unverifiable")
    diverged = probe_digest(r1) != probe_digest(r2)
    if diverged:
        reasons.append("the two runs returned different exit codes or output")
    return {"command": command, "ok": not reasons, "reasons": reasons, "state_changes": changes,
            "output_diverged": diverged, "runs": [r1, r2]}


def _probe_plan(feature_map: list[Any]) -> list[tuple[dict[str, Any], str]]:
    """``(feature, command)`` of every `read_only: true` feature command, in order."""
    return [(f, c) for f in feature_map if isinstance(f, dict) and f.get("read_only") is True
            for c in str_list(f.get("commands"))]


def read_only_commands(feature_map: list[Any]) -> list[str]:
    """Every command `run_read_only_probes` would run for ``feature_map``."""
    return [command for _, command in _probe_plan(feature_map)]


def run_read_only_probes(
    repo_path: str | Path, *, feature_map: Optional[list[Any]] = None, timeout: int = DEFAULT_HOOK_TIMEOUT,
    approval_key: Optional[str] = None, approval: Optional[dict[str, Any]] = None,
    runner_session: Optional[EnvSession] = None, cache_env: Optional[Mapping[str, str]] = None,
    cache_root: Optional[str] = None, cache_env_opt_outs: Optional[Collection[str]] = None,
) -> dict[str, Any]:
    """Verify every `read_only: true` feature command is a pure query: each runs twice, must exit 0 both times,
    leave git status, the git index and every tracked/untracked/`watch_paths` file untouched, and return the same
    `(exit_code, stdout_sha256, stderr_sha256)`. ``ok`` is False on any violation. Fails closed
    (`HarnessApprovalError`, nothing run) unless the owner approved every command and the active ``runtime`` (see
    `run_harness_hooks`); commands run in ``runner_session`` or ONE session of that runtime, while every snapshot
    stays on the host. ``cache_env`` (default: the manifest's effective one) resolves below the caller's
    ``cache_root`` (shared with setup and hooks), else its own `cache_root_scope` root, whose fallback warning lands
    in ``warnings``. Every ``cache_env_opt_outs`` name (default: the manifest's) is unset in each probe."""
    root = Path(repo_path).expanduser()
    manifest = discover_harness(root)["manifest"]
    fmap = feature_map if feature_map is not None else str_feature_map(manifest)
    if cache_env is None:
        cache_env = effective_stack_metadata(manifest)["cache_env"]
    if cache_env_opt_outs is None:
        cache_env_opt_outs = effective_cache_env_opt_outs(manifest)
    plan = _probe_plan(fmap)
    verdict = enforce_harness_approval(root, approval=approval, approval_key=approval_key,
                                       read_only_probe_commands=read_only_commands(fmap),
                                       **execution_approval_kwargs(manifest, []))
    is_git = is_git_repo_path(root)
    results: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []
    try:
        with cache_root_scope(root, cache_env if plan else None, approval_key, verdict, cache_root) as (
                shared_root, warnings), runner_session_scope(root, manifest, runner_session) as session:
            cache_vars = cache_env_vars(session, cache_env, shared_root, root)
            for feat, command in plan:
                res = {"feature": str(feat.get("id")), **run_read_only_probe(
                    root, command, str_list(feat.get("watch_paths")), is_git, timeout, session, cache_vars,
                    cache_env_opt_outs)}
                results.append(res)
                if not res["ok"]:
                    errors.append(f"Read-only probe for feature {res['feature']!r} command `{command}` is not a pure "
                                  "query: " + "; ".join(res["reasons"]))
    except EnvRunnerError as exc:
        errors.append(owned_session_failure(exc, runner_session))
    except ValueError as exc:  # a cache_env entry resolving outside the cache root: nothing ran
        errors.append(str(exc))
    return {"ok": not errors, "ran": len(results), "passed": sum(1 for r in results if r["ok"]),
            "results": results, "errors": errors, "warnings": warnings}
