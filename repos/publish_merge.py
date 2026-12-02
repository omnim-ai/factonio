"""Exact-HEAD ``merge_pr`` and exact-SHA ``publish_pr`` with live readback, snapshot, and trail rows."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from ..config import get_repo, resolve_merge_method, single_line
from ..git_cli import git_err
from ..metrics import capture_metrics_snapshot, card_targets, classify_phase
from ..store_kanban import chunked_in_query, open_kanban_ro, resolve_kanban_db_path, select_list, table_columns
from ..validators import (
    OWNER_REPO_RE,
    normalize_repo,
    validate_branch_field,
    validate_default_branch,
    validate_full_sha,
    validate_git_ref_name,
)
from ..vocabulary import MERGE_METHODS
from .git_ops import (
    gh_call_kwargs,
    gh_repo_arg,
    is_configured_remote,
    is_local_only_repo,
    local_only_error,
    repo_host,
    sync_local_default_branch,
    validate_remote,
    verify_commit,
)
from .pr_gate import comment_id, enqueue_gate_hold, inspect_pr_gate, record_gate_row
from .registry import registered_checkout

# Patch seams (`factonio.repos._run_gh`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]


def _resolve_merge_method_or_refuse(repo_spec: str, method: Any) -> str | dict[str, Any]:
    """The resolved merge method, or a refusal result when ``method`` or a stored method is invalid.

    Precedence: explicit ``method`` -> ``repo.merge_method`` -> ``settings.default_merge_method`` -> ``"squash"``.
    """
    try:
        return resolve_merge_method(repo_slug=repo_spec, override=method)
    except ValueError as exc:
        return {"ok": False, "merged": False, "queued": False, "refused": True, "error": str(exc)}


def _record_merge(
    repo_spec: str, pr_number: Any, res: dict[str, Any], *,
    expected_head_sha: Optional[str], method: Optional[str], allow_patch_continuity: bool, allow_stacked_merge: bool,
    tenant: Optional[str], card_id: Optional[str], actor: Optional[str],
) -> None:
    if res.get("merged"):
        result = "merged"
    elif res.get("queued"):
        result = "queued"
    else:
        result = "refused"
    pr_number = int(pr_number)
    gate = res.get("gate")
    if not isinstance(gate, dict):
        gate = {}
    if result == "refused" and gate.get("is_stacked") and not allow_stacked_merge:
        why = f"Refused stacked PR #{pr_number} on {gate.get('base_branch')!r}: merge the stack bottom-up and restack"
    else:
        why = str(res.get("error") or f"PR #{pr_number} {result}")
    used_method = res.get("method") or method
    record_gate_row(
        "merge_pr", phase="merge", repo_spec=repo_spec, why=why, fallback=f"PR #{pr_number} {result}",
        evidence={
            "pr_number": pr_number,
            "head_sha": res.get("head_sha") or gate.get("head_sha"),
            "expected_head_sha": expected_head_sha,
            # An unresolved (invalid) method records None; never echo caller text into evidence.
            "method": used_method if used_method in MERGE_METHODS else None,
            "url": res.get("url"),
            # Overrides are logged only when used so trail audits can flag them.
            **({"allow_stacked_merge": True} if allow_stacked_merge else {}),
            **({"allow_patch_continuity": True} if allow_patch_continuity else {}),
        },
        result=result, tenant=tenant, card_id=card_id, actor=actor,
    )
    if result == "refused":
        target = {**gate, "repo": gate.get("repo") or _canonical_repo(repo_spec), "pr_number": pr_number}
        enqueue_gate_hold(repo_spec, target, decision="merge_pr", result=result, reason=why)


def merge_pr(
    repo_spec: str,
    pr_number: int,
    *,
    expected_head_sha: Optional[str] = None,
    method: Optional[str] = None,
    delete_branch: bool = True,
    tenant: Optional[str] = None,
    allow_patch_continuity: bool = False,
    allow_stacked_merge: bool = False,
    check_trunk_drift: bool = True,
    fetch: bool = False,
    record_trail: bool = True,
    card_id: Optional[str] = None,
    actor: str = "orchestrator",
) -> dict[str, Any]:
    """Merge a verified PR; with ``record_trail`` append one ``merge_pr`` row (merged/queued/refused).

    The internal gate inspection never records its own ``pr_gate`` row. See ``_merge_pr``.
    A blank ``tenant`` is inferred read-only from ``kanban.db`` (see ``_resolve_merge_trail_context``)
    for both the trail row and the merge metrics snapshot. An omitted ``method`` resolves through
    ``resolve_merge_method``; an invalid one refuses with zero ``gh`` calls.
    """
    tenant, card_id = _resolve_merge_trail_context(repo_spec, pr_number, tenant=tenant, card_id=card_id)
    outcome = _resolve_merge_method_or_refuse(repo_spec, method)
    resolved = outcome if isinstance(outcome, str) else None
    res = outcome if isinstance(outcome, dict) else _merge_pr(
        repo_spec, pr_number, expected_head_sha=expected_head_sha, method=resolved, delete_branch=delete_branch,
        tenant=tenant, allow_patch_continuity=allow_patch_continuity, allow_stacked_merge=allow_stacked_merge,
        check_trunk_drift=check_trunk_drift, fetch=fetch,
    )
    if record_trail:
        _record_merge(
            repo_spec, pr_number, res, expected_head_sha=expected_head_sha, method=resolved,
            allow_patch_continuity=bool(allow_patch_continuity), allow_stacked_merge=bool(allow_stacked_merge),
            tenant=tenant, card_id=card_id, actor=actor,
        )
    return res


TaskRuns = Sequence[tuple[Mapping[str, Any], Sequence[Mapping[str, Any]]]]


def _card_pr_matches(task: Mapping[str, Any], runs: Sequence[Mapping[str, Any]], repo: str, number: int) -> bool:
    pr, _local = card_targets(dict(task), [dict(r) for r in runs])
    return bool(pr) and str(pr.get("repo") or "").lower() == repo and pr.get("number") == number


def _created_at(task: Mapping[str, Any]) -> float:
    ts = task.get("created_at")
    return float(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) and ts == ts else 0.0


def _newest_card_id(tasks: Sequence[Mapping[str, Any]]) -> Optional[str]:
    if not tasks:
        return None
    newest = max(tasks, key=lambda t: (_created_at(t), str(t.get("id") or "")))
    return str(newest.get("id") or "") or None


def infer_merge_trail_context(repo: str, pr_number: int, task_runs: TaskRuns) -> tuple[Optional[str], Optional[str]]:
    """Pure: ``(tenant, card_id)`` of the Kanban cards targeting ``repo#pr_number``.

    Fails closed to ``(None, None)`` unless exactly one distinct non-empty tenant matches. ``card_id``
    is the newest matching ``implement`` card, else the newest matching card (``created_at``, then id).
    """
    if not isinstance(repo, str) or not repo.strip() or isinstance(pr_number, bool) or not isinstance(pr_number, int):
        return None, None
    if pr_number < 1:
        return None, None
    target = repo.strip().lower()
    matches = [
        t for t, runs in task_runs
        if isinstance(t.get("tenant"), str) and t["tenant"].strip() and _card_pr_matches(t, runs, target, pr_number)
    ]
    tenants = {str(t["tenant"]).strip() for t in matches}
    if len(tenants) != 1:
        return None, None
    impls = [t for t in matches if classify_phase(dict(t)) == "implement"]
    return tenants.pop(), _newest_card_id(impls) or _newest_card_id(matches)


_INFER_TASK_COLUMNS = ("id", "title", "tenant", "skills", "body", "result", "created_at")


def _load_kanban_cards_for_pr_inference(db_path: Optional[Path] = None) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """Read-only ``(task, runs)`` pairs for tenant-tagged cards; ``[]`` when the board is absent or unreadable."""
    try:
        conn = open_kanban_ro(db_path if db_path is not None else resolve_kanban_db_path())
        if conn is None:
            return []
        with closing(conn):
            cols = select_list(_INFER_TASK_COLUMNS, table_columns(conn, "tasks"))
            tasks = [dict(r) for r in conn.execute(
                f"SELECT {cols} FROM tasks WHERE tenant IS NOT NULL AND TRIM(tenant) != ''"
            ).fetchall()]
            runs: dict[str, list[dict[str, Any]]] = {}
            for r in chunked_in_query(
                conn, "SELECT task_id, metadata FROM task_runs WHERE task_id IN ({placeholders}) ORDER BY id ASC",
                [t["id"] for t in tasks],
            ):
                runs.setdefault(str(r["task_id"]), []).append(dict(r))
    except (sqlite3.Error, OSError):
        return []
    return [(t, runs.get(str(t["id"]), [])) for t in tasks]


def _canonical_repo(repo_spec: str) -> Optional[str]:
    entry = get_repo(repo_spec)
    if entry and isinstance(entry.get("repo"), str) and entry["repo"].strip():
        return str(entry["repo"])
    try:
        return normalize_repo(repo_spec)[0]
    except ValueError:
        return None


def _resolve_merge_trail_context(
    repo_spec: str, pr_number: int, *, tenant: Optional[str], card_id: Optional[str],
) -> tuple[Optional[str], Optional[str]]:
    """Explicit ``tenant`` wins unchanged; a blank one is inferred read-only from ``kanban.db`` or left unset."""
    if isinstance(tenant, str) and tenant.strip():
        return tenant, card_id
    repo = _canonical_repo(repo_spec)
    if repo is None or isinstance(pr_number, bool) or not isinstance(pr_number, int):
        return tenant, card_id
    inferred_tenant, inferred_card = infer_merge_trail_context(repo, pr_number, _load_kanban_cards_for_pr_inference())
    if inferred_tenant is None:
        return tenant, card_id
    keep = isinstance(card_id, str) and card_id.strip()
    return inferred_tenant, card_id if keep else inferred_card


def _merge_refusal(
    gate: dict[str, Any],
    pr_number: int,
    *,
    expected_head_sha: Optional[str],
    allow_patch_continuity: bool,
    allow_stacked_merge: bool,
) -> Optional[dict[str, Any]]:
    if gate.get("is_stacked") and not allow_stacked_merge:
        return {
            "ok": False,
            "merged": False,
            "queued": False,
            "refused": True,
            "error": (
                f"PR #{int(pr_number)} is stacked on {gate.get('base_branch')!r} "
                f"(default branch {gate.get('default_branch')!r}); merge the stack bottom-up and restack, "
                "or pass allow_stacked_merge=True to merge into the parent branch deliberately"
            ),
            "gate": gate,
        }
    continuity = gate.get("patch_continuity")
    if expected_head_sha and gate.get("head_sha") != expected_head_sha:
        if not (allow_patch_continuity and isinstance(continuity, dict) and continuity.get("continuous")):
            detail = ""
            if allow_patch_continuity and isinstance(continuity, dict):
                detail = f" (patch continuity not proven: {continuity.get('reason') or continuity.get('error')})"
            return {
                "ok": False,
                "merged": False,
                "queued": False,
            "refused": True,
                "error": (
                    f"HEAD mismatch: expected {expected_head_sha}, live PR is at {gate.get('head_sha')}{detail}"
                ),
                "gate": gate,
                "patch_continuity": continuity,
            }
    if not gate.get("ready_to_merge"):
        return {
            "ok": False,
            "merged": False,
            "queued": False,
            "refused": True,
            "error": "PR failed merge gate: " + "; ".join(gate.get("blockers") or []),
            "gate": gate,
        }
    return None


def _merge_confirmed(
    repo_spec: str, gate: dict[str, Any], live: dict[str, Any], base_result: dict[str, Any], *,
    tenant: Optional[str],
) -> dict[str, Any]:
    repo_entry = get_repo(repo_spec) or get_repo(str(gate["repo"]))
    branch = (
        live.get("baseRefName")
        or gate.get("base_branch")
        or (repo_entry or {}).get("default_branch")
        or "main"
    )
    local_path = Path(str(repo_entry["path"])) if repo_entry and repo_entry.get("path") else None
    if local_path is not None and (local_path / ".git").exists():
        local_synced, local_sync_note = sync_local_default_branch(local_path, str(branch))
    else:
        local_synced, local_sync_note = False, "skipped: local checkout not registered or missing"
    snapshot = capture_metrics_snapshot(
        source="merge",
        repo_slug=str((repo_entry or {}).get("slug") or gate["repo"]),
        tenant=tenant,
        extra={"pr_number": gate["pr_number"], "head_sha": gate["head_sha"], "url": gate["url"]},
    )
    return {
        "ok": True,
        "merged": True,
        "queued": False,
        **base_result,
        "base_branch": str(branch),
        "state": live.get("state"),
        "merged_at": live.get("mergedAt"),
        "local_synced": local_synced,
        "local_sync_note": local_sync_note,
        "metrics_snapshot_id": (snapshot or {}).get("id"),
    }


def _run_gh_merge(
    gate: dict[str, Any], pr_number: int, method: str, delete_branch: bool, host: Optional[str] = None,
) -> subprocess.CompletedProcess[str]:
    flag = {"squash": "--squash", "merge": "--merge", "rebase": "--rebase"}[method]
    args = ["pr", "merge", str(int(pr_number)), "--repo", gh_repo_arg(str(gate["repo"]), host), flag]
    if delete_branch:
        args.append("--delete-branch")
    if gate.get("head_sha"):
        args.extend(["--match-head-commit", str(gate["head_sha"])])
    return _facade._run_gh(args, **gh_call_kwargs(host, timeout=60))


def _merge_base_result(
    gate: dict[str, Any], method: str, delete_branch: bool, expected_head_sha: Optional[str]
) -> dict[str, Any]:
    base_result = {
        "repo": gate["repo"],
        "pr_number": gate["pr_number"],
        "url": gate["url"],
        "head_sha": gate["head_sha"],
        "method": method,
        "base_branch": gate.get("base_branch"),
        "is_stacked": bool(gate.get("is_stacked")),
        "delete_branch": bool(delete_branch),
    }
    if expected_head_sha and gate.get("head_sha") != expected_head_sha:
        base_result["expected_head_sha"] = expected_head_sha
        base_result["patch_continuity"] = gate.get("patch_continuity")
    return base_result


def _read_live_merge_state(
    gate: dict[str, Any], pr_number: int, host: Optional[str] = None,
) -> tuple[Any, subprocess.CompletedProcess[str]]:
    readback = _facade._run_gh([
        "pr", "view", str(int(pr_number)), "--repo", gh_repo_arg(str(gate["repo"]), host),
        "--json", "state,mergedAt,baseRefName",
    ], **gh_call_kwargs(host))
    live: Any = None
    if readback.returncode == 0:
        try:
            live = json.loads(readback.stdout or "")
        except ValueError:
            live = None
    return live, readback


def _readback_merge_state(
    repo_spec: str, gate: dict[str, Any], pr_number: int, base_result: dict[str, Any], *, tenant: Optional[str],
    host: Optional[str] = None,
) -> dict[str, Any]:
    live, readback = _read_live_merge_state(gate, pr_number, host)
    if not isinstance(live, dict):
        detail = (readback.stderr or readback.stdout or "").strip() if readback.returncode != 0 else "invalid JSON"
        return {
            "ok": False,
            "merged": False,
            "queued": False,
            "error": f"gh pr merge exited 0 but live PR state readback failed: {detail}",
            "gate": gate,
        }
    live_state = str(live.get("state") or "").upper()
    if live_state == "MERGED" and live.get("mergedAt"):
        return _merge_confirmed(repo_spec, gate, live, base_result, tenant=tenant)
    if live_state == "CLOSED":
        return {
            "ok": False,
            "merged": False,
            "queued": False,
            "error": "PR is CLOSED without merging after gh pr merge",
            "gate": gate,
        }
    return {
        "ok": True,
        "merged": False,
        "queued": True,
        **base_result,
        "state": live.get("state"),
        "local_synced": False,
        "local_sync_note": "skipped: PR queued or not yet merged",
    }


def _merge_pr(
    repo_spec: str,
    pr_number: int,
    *,
    expected_head_sha: Optional[str] = None,
    method: Optional[str] = None,
    delete_branch: bool = True,
    tenant: Optional[str] = None,
    allow_patch_continuity: bool = False,
    allow_stacked_merge: bool = False,
    check_trunk_drift: bool = True,
    fetch: bool = False,
) -> dict[str, Any]:
    """Verify PR gates, merge via `gh pr merge`, then confirm the live PR state.

    Refuses a stacked PR (base is not the default branch) unless ``allow_stacked_merge=True``: merge
    stacks bottom-up (parent first, then restack). A live head that differs from ``expected_head_sha``
    is refused unless ``allow_patch_continuity=True`` and ``git patch-id --stable`` proves the live head
    carries the identical verified patch (the merge still pins the live head with
    ``--match-head-commit``). Rebase-required trunk drift (``check_trunk_drift``) blocks like any gate.

    Local sync targets the PR's true base branch (``baseRefName``), so a stacked PR fast-forwards
    its parent branch rather than the default branch. ``delete_branch=False`` keeps the head branch.

    Refuses on stale HEAD or any gate blocker. After `gh pr merge` exits 0 the PR is read
    back: only a confirmed ``MERGED`` state reports ``merged: True`` (and fast-forwards the
    registered local default branch when safe); queued/auto-merge PRs report
    ``queued: True``; a PR closed without merging is an error. A confirmed merge also
    captures a best-effort ``source="merge"`` metrics snapshot tagged with the repo and
    ``tenant`` (``metrics_snapshot_id``, ``None`` if the capture failed).
    """
    resolved = _resolve_merge_method_or_refuse(repo_spec, method)
    if isinstance(resolved, dict):
        return resolved
    gate = inspect_pr_gate(
        repo_spec,
        pr_number,
        verified_head_sha=expected_head_sha or None,
        check_trunk_drift=check_trunk_drift,
        fetch=fetch,
        record_trail=False,
    )
    if not gate.get("ok"):
        # A local-only repository is a deliberate refusal; gh/network gate failures stay errors.
        refused = {"refused": True} if gate.get("local_only") else {}
        return {**gate, "merged": False, "queued": False, **refused}
    refusal = _merge_refusal(
        gate, pr_number, expected_head_sha=expected_head_sha,
        allow_patch_continuity=allow_patch_continuity, allow_stacked_merge=allow_stacked_merge,
    )
    if refusal is not None:
        return refusal
    host = repo_host(get_repo(repo_spec))
    proc = _run_gh_merge(gate, pr_number, resolved, delete_branch, host)
    if proc.returncode != 0:
        return {
            "ok": False,
            "merged": False,
            "queued": False,
            "error": (proc.stderr or proc.stdout or f"gh merge exit {proc.returncode}").strip(),
            "gate": gate,
        }
    base_result = _merge_base_result(gate, resolved, delete_branch, expected_head_sha)
    return _readback_merge_state(repo_spec, gate, pr_number, base_result, tenant=tenant, host=host)


_PR_URL_RE = re.compile(r"https://\S+/pull/(\d+)\b")
_PUBLISH_EVIDENCE_KEYS = (
    "repo", "branch", "base_branch", "head_sha", "expected_head_sha", "pr_number", "url", "draft",
)


def _echo(value: Any) -> Optional[str]:
    """Bounded echo of caller input into results/trail evidence before it is validated."""
    # Lone surrogates are replaced and NULs dropped so a refusal can still be written to trail.db.
    if not isinstance(value, str):
        return None
    return value[:200].encode("utf-8", "replace").decode("utf-8").replace("\x00", "")


def _trail_safe(value: Any) -> str:
    """Untruncated UTF-8-safe, NUL-free form of a trail context field; non-strings become ``""``."""
    if not isinstance(value, str):
        return ""
    return value.encode("utf-8", "replace").decode("utf-8").replace("\x00", "")


def _validate_git_ref_name(cwd: Path, name: str, field: str) -> None:
    """Refuse anything git would not accept as a plain branch name (via the ``_run_git`` seam)."""
    validate_git_ref_name(cwd, name, field, run_git=_facade._run_git)


def _record_publish(result: dict[str, Any], *, outcome: str, reason: str, repo_slug: str,
                    tenant: Optional[str], card_id: Optional[str], actor: Optional[str]) -> None:
    from ..trail import record_transition

    evidence: dict[str, Any] = {k: result.get(k) for k in _PUBLISH_EVIDENCE_KEYS}
    # The `gate` artifact keeps every row (refusals included) auditable as a high-stakes decision.
    evidence["gate"] = {
        "check": reason,
        "pushed": bool(result.get("pushed")),
        "created": bool(result.get("created")),
        "published": bool(result.get("published")),
    }
    if outcome == "published":
        why = f"Published PR #{result.get('pr_number')} at verified HEAD {result.get('head_sha')}"
    else:
        why = str(result.get("error") or f"publish {outcome}")
    # Sanitized independently of preflight so the row lands even when these fields were the bad input.
    record_transition(
        "publish_pr",
        tenant=_trail_safe(tenant),
        repo_slug=repo_slug,
        phase="publish",
        card_id=_trail_safe(card_id),
        actor=_trail_safe(actor).strip() or "orchestrator",
        why=why[:500],
        evidence=evidence,
        result=outcome,
    )


_Finish = Callable[..., dict[str, Any]]


def _publish_preflight(
    result: dict[str, Any],
    repo_spec: str,
    branch: str,
    *,
    expected_head_sha: str,
    title: str,
    body: Optional[str],
    body_file: Optional[str],
    base_branch: Optional[str],
    draft: bool,
    remote: str,
    tenant: Optional[str],
    card_id: Optional[str],
    actor: Optional[str],
) -> tuple[str, str, str, str, str, Optional[str]]:
    for field, value, optional in (
        ("repo", repo_spec, False), ("branch", branch, False), ("expected_head_sha", expected_head_sha, False),
        ("title", title, False), ("body", body, True), ("body_file", body_file, True),
        ("base_branch", base_branch, True), ("remote", remote, False),
        ("tenant", tenant, True), ("card_id", card_id, True),
    ):
        _facade._require_clean_str(value, field, optional=optional)
    _facade._require_clean_str(actor, "actor", optional=True, non_empty=True)
    spec = repo_spec.strip()
    if not spec:
        raise ValueError("repo must be a registered slug or 'owner/repo'")
    if not isinstance(draft, bool):
        raise ValueError(f"draft must be a boolean; got {type(draft).__name__}")
    clean_branch = validate_branch_field(branch, "branch")
    result["branch"] = clean_branch
    clean_remote = validate_remote(remote)
    sha = validate_full_sha(expected_head_sha)
    result["expected_head_sha"] = sha
    clean_title = single_line(title) if isinstance(title, str) else ""
    if not clean_title:
        raise ValueError("title must be a non-empty single line")
    if body is not None and body_file is not None:
        raise ValueError("pass either body or body_file, not both")
    clean_base = validate_branch_field(base_branch, "base_branch") if base_branch is not None else None
    return spec, clean_branch, clean_remote, sha, clean_title, clean_base


def _publish_body_text(
    finish: _Finish, body: Optional[str], body_file: Optional[str],
) -> tuple[str, Optional[dict[str, Any]]]:
    if body_file is not None:
        if not (isinstance(body_file, str) and body_file.strip()):
            return "", finish("refused", "invalid_input", f"body_file must be a non-empty path; got {_echo(body_file)!r}")
        try:
            body_text = Path(body_file).expanduser().read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            return "", finish("refused", "body_file_unreadable", f"cannot read body_file {body_file[:200]!r}: {exc}")
    else:
        body_text = body or ""
    try:
        _facade._require_clean_str(body_text, "body_file content" if body_file is not None else "body")
    except ValueError as exc:
        return "", finish("refused", "invalid_input", str(exc))
    return body_text, None


def _apply_normalized_repo(result: dict[str, Any], spec: str, repo_slug: str) -> str:
    try:
        result["repo"], repo_slug = normalize_repo(spec)
    except ValueError:
        pass
    return repo_slug


def _publish_target_base(
    finish: _Finish,
    result: dict[str, Any],
    entry: dict[str, Any],
    cwd: Path,
    clean_branch: str,
    clean_base: Optional[str],
) -> tuple[str, Optional[dict[str, Any]]]:
    try:
        target_base = clean_base or validate_default_branch(str(entry.get("default_branch") or "main"))
    except ValueError as exc:
        return "", finish("refused", "invalid_input", str(exc))
    result["base_branch"] = target_base
    try:
        _facade._require_clean_str(target_base, "base_branch")
        _validate_git_ref_name(cwd, clean_branch, "branch")
        _validate_git_ref_name(cwd, target_base, "base_branch")
    except ValueError as exc:
        return "", finish("refused", "invalid_input", str(exc))
    except (OSError, subprocess.SubprocessError) as exc:
        return "", finish("refused", "git_unavailable", f"cannot validate branch names: {exc}")
    if clean_branch == target_base:
        return "", finish(
            "refused", "branch_is_base",
            f"Refusing to publish {clean_branch!r}: it is the target base branch; publish a feature branch",
        )
    return target_base, None


def _publish_check_local(
    finish: _Finish, result: dict[str, Any], cwd: Path, clean_branch: str, clean_remote: str, sha: str,
) -> Optional[dict[str, Any]]:
    try:
        local_head = verify_commit(cwd, f"refs/heads/{clean_branch}")
    except (OSError, subprocess.SubprocessError) as exc:
        return finish("refused", "git_unavailable", f"cannot inspect local branch: {exc}")
    if not local_head:
        return finish("refused", "missing_branch", f"Local branch refs/heads/{clean_branch} does not exist in {cwd}")
    result["head_sha"] = local_head.lower()
    if local_head.lower() != sha:
        return finish(
            "refused", "head_drift",
            f"HEAD drift: refs/heads/{clean_branch} is at {local_head}, expected verified {sha}",
        )

    try:
        configured = is_configured_remote(cwd, clean_remote)
    except (OSError, subprocess.SubprocessError) as exc:
        return finish("refused", "git_unavailable", f"cannot list git remotes: {exc}")
    if not configured:
        return finish(
            "refused", "unknown_remote",
            f"remote {clean_remote!r} is not a configured git remote in {cwd}; refusing to push",
        )
    return None


def _publish_push(
    finish: _Finish, cwd: Path, clean_remote: str, sha: str, clean_branch: str,
) -> Optional[dict[str, Any]]:
    try:
        push = _facade._run_git(["push", clean_remote, f"{sha}:refs/heads/{clean_branch}"], cwd=cwd, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return finish("error", "push_failed", f"git push failed: {exc}")
    if push.returncode != 0:
        return finish("error", "push_failed", git_err(push, "push"))
    return None


def _publish_create(
    finish: _Finish,
    body_text: str,
    *,
    full_repo: str,
    target_base: str,
    clean_branch: str,
    clean_title: str,
    draft: bool,
    host: Optional[str] = None,
) -> tuple[Any, Optional[dict[str, Any]]]:
    tmp_path: Optional[str] = None
    try:
        fd, tmp_path = _facade.tempfile.mkstemp(prefix="factonio-pr-body-", suffix=".md")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body_text)
        args = [
            "pr", "create", "--repo", gh_repo_arg(full_repo, host), "--base", target_base, "--head", clean_branch,
            "--title", clean_title, "--body-file", tmp_path,
        ]
        if draft:
            args.append("--draft")
        created = _facade._run_gh(args, **gh_call_kwargs(host, timeout=60))
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        # ValueError covers UnicodeError on the body write; preflight should already have refused it.
        return None, finish("error", "create_failed", f"gh pr create failed: {exc}")
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except FileNotFoundError:
                pass
    return created, None


def _publish_readback(full_repo: str, pr_ref: str, host: Optional[str] = None) -> tuple[Any, str]:
    live: Any = None
    detail = "invalid JSON"
    try:
        view = _facade._run_gh(
            ["pr", "view", pr_ref, "--repo", gh_repo_arg(full_repo, host),
             "--json", "number,url,headRefOid,baseRefName,state,isDraft"],
            **gh_call_kwargs(host, timeout=30),
        )
        if view.returncode == 0:
            live = json.loads(view.stdout or "")
        else:
            detail = (view.stderr or view.stdout or f"exit {view.returncode}").strip()
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        detail = str(exc)
    return live, detail


def _apply_live_pr(result: dict[str, Any], live: dict[str, Any]) -> tuple[str, str]:
    number = comment_id(live.get("number"))
    result["pr_number"] = number if number and number > 0 else None
    result["url"] = str(live.get("url") or "") or None
    result["state"] = live.get("state")
    result["draft"] = bool(live.get("isDraft"))
    live_head = str(live.get("headRefOid") or "").lower()
    live_base = str(live.get("baseRefName") or "")
    return live_head, live_base


def _publish_finisher(
    result: dict[str, Any], slug: list[str], *,
    tenant: Optional[str], card_id: Optional[str], actor: Optional[str],
) -> _Finish:
    """Build the trail-recording ``finish``; ``slug[0]`` is read at call time so later re-resolution applies."""
    def finish(outcome: str, reason: str, error: Optional[str] = None) -> dict[str, Any]:
        if error:
            result["error"] = error
        result["refused"] = outcome == "refused"
        _record_publish(result, outcome=outcome, reason=reason, repo_slug=slug[0],
                        tenant=tenant, card_id=card_id, actor=actor)
        return result
    return finish


def _resolve_publish_checkout(
    finish: _Finish, result: dict[str, Any], spec: str, slug: list[str],
) -> tuple[Any, Optional[Path], str, Optional[dict[str, Any]]]:
    entry, cwd = registered_checkout(spec)
    if entry is None:
        slug[0] = _apply_normalized_repo(result, spec, slug[0])
        return None, None, "", finish("refused", "unregistered_repo", f"Repository {spec!r} is not registered with Factonio")
    slug[0] = str(entry.get("slug") or "")
    full_repo = str(entry.get("repo") or "")
    if not OWNER_REPO_RE.match(full_repo):
        return None, None, "", finish(
            "refused", "unregistered_repo", f"Registered entry for {spec!r} has no valid owner/repo"
        )
    result["repo"] = full_repo
    if is_local_only_repo(entry):
        return None, None, "", finish("refused", "local_only", local_only_error(entry, "publish (git push + PR)"))
    try:
        repo_host(entry)
    except ValueError as exc:
        return None, None, "", finish("refused", "invalid_input", str(exc))
    if cwd is None:
        return None, None, "", finish(
            "refused", "missing_checkout", f"Local checkout for {full_repo} is not registered or missing"
        )
    return entry, cwd, full_repo, None


def _create_and_verify_pr(
    finish: _Finish,
    result: dict[str, Any],
    body_text: str,
    *,
    full_repo: str,
    target_base: str,
    clean_branch: str,
    clean_title: str,
    draft: bool,
    sha: str,
    host: Optional[str] = None,
) -> dict[str, Any]:
    created, stop = _publish_create(
        finish, body_text, full_repo=full_repo, target_base=target_base, clean_branch=clean_branch,
        clean_title=clean_title, draft=draft, host=host,
    )
    if stop is not None:
        return stop
    if created.returncode != 0:
        detail = (created.stderr or created.stdout or f"exit {created.returncode}").strip()
        return finish("error", "create_failed", f"gh pr create failed: {detail}")
    result["created"] = True

    urls = _PR_URL_RE.findall(created.stdout or "")
    pr_ref = urls[-1] if urls else clean_branch
    live, detail = _publish_readback(full_repo, pr_ref, host)
    if not isinstance(live, dict):
        return finish("error", "readback_failed", f"gh pr create succeeded but live PR readback failed: {detail}")

    live_head, live_base = _apply_live_pr(result, live)
    if result["pr_number"] is None or live_head != sha or live_base != target_base:
        return finish(
            "error", "readback_mismatch",
            f"live PR does not match the verified publish (head {live_head or '?'} vs {sha}, "
            f"base {live_base or '?'} vs {target_base})",
        )
    result["head_sha"] = live_head
    result["ok"] = True
    result["published"] = True
    return finish("published", "published")


def publish_pr(
    repo_spec: str,
    branch: str,
    *,
    expected_head_sha: str,
    title: str,
    body: Optional[str] = None,
    body_file: Optional[str] = None,
    base_branch: Optional[str] = None,
    draft: bool = False,
    remote: str = "origin",
    tenant: Optional[str] = None,
    card_id: Optional[str] = None,
    actor: Optional[str] = "orchestrator",
) -> dict[str, Any]:
    """Push a verified local branch by exact SHA and open its GitHub PR (explicit publish step).

    Every precondition is checked before any remote call: valid inputs, a registered repo with a
    local checkout, ``branch`` distinct from the target base, and ``refs/heads/<branch>`` resolving
    to exactly ``expected_head_sha``. Any failure returns ``ok: False`` with ``refused: True`` and
    nothing pushed. The push sends ``<expected_head_sha>:refs/heads/<branch>`` (never the moving
    branch name), the body travels via a temporary ``--body-file`` that is always removed, and
    success is reported only after ``gh pr view`` confirms the live PR head and base. Each call
    appends a ``publish_pr`` row (``phase="publish"``) to ``trail.db``.
    """
    result: dict[str, Any] = {
        "ok": False,
        "published": False,
        "pushed": False,
        "created": False,
        "refused": False,
        "repo": None,
        "pr_number": None,
        "url": None,
        "head_sha": None,
        "expected_head_sha": _echo(expected_head_sha),
        "branch": _echo(branch),
        "base_branch": _echo(base_branch),
        "draft": draft if isinstance(draft, bool) else None,
        "state": None,
    }
    # trail.record_transition maps a registered spec to its slug and keeps unknown specs verbatim.
    slug = [(_echo(repo_spec.strip()) or "") if isinstance(repo_spec, str) else ""]
    finish = _publish_finisher(result, slug, tenant=tenant, card_id=card_id, actor=actor)

    try:
        spec, clean_branch, clean_remote, sha, clean_title, clean_base = _publish_preflight(
            result, repo_spec, branch, expected_head_sha=expected_head_sha, title=title, body=body,
            body_file=body_file, base_branch=base_branch, draft=draft, remote=remote,
            tenant=tenant, card_id=card_id, actor=actor,
        )
    except ValueError as exc:
        return finish("refused", "invalid_input", str(exc))

    body_text, stop = _publish_body_text(finish, body, body_file)
    if stop is not None:
        return stop

    entry, cwd, full_repo, stop = _resolve_publish_checkout(finish, result, spec, slug)
    if stop is not None or cwd is None:
        return stop or result
    target_base, stop = _publish_target_base(finish, result, entry, cwd, clean_branch, clean_base)
    if stop is not None:
        return stop

    stop = _publish_check_local(finish, result, cwd, clean_branch, clean_remote, sha)
    if stop is not None:
        return stop

    stop = _publish_push(finish, cwd, clean_remote, sha, clean_branch)
    if stop is not None:
        return stop
    result["pushed"] = True

    return _create_and_verify_pr(
        finish, result, body_text, full_repo=full_repo, target_base=target_base, clean_branch=clean_branch,
        clean_title=clean_title, draft=draft, sha=sha, host=repo_host(entry),
    )
