"""Exact-HEAD Change landing (``land_change`` rows) and exact-SHA publishing (``publish_change`` rows) with live
readback, snapshot, and trail rows, routed per forge (GitHub ``gh``; GitLab / local through the Forge Adapter)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from ..config.config import get_repo, resolve_land_method, resolve_merge_method, single_line
from ..foundation.git_cli import git_err
from ..metrics import capture_metrics_snapshot, card_targets, classify_phase
from ..foundation.ports import ChangeCreatedError, CreateChangeReq, LandReq
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN,
    chunked_in_query,
    load_runs_by_task,
    open_kanban_ro,
    query_local_build_title,
    query_local_verify_cards,
    resolve_kanban_db_path,
    select_list,
    table_columns,
    task_workstream,
)
from ..trail import find_active_spawn_verify, log_decision_once, query_decisions_by_name_safe, trail_writable
from ..trail.countersign import (
    COUNTERSIGN_VERDICTS,
    countersign_covers,
    find_countersigns,
    latest_mechanical_verify_receipts,
    mechanical_verify_rows,
    merged_landing,
)
from ..foundation.validators import (
    is_full_sha,
    normalize_repo,
    validate_branch_field,
    validate_change_id,
    validate_default_branch,
    validate_full_sha,
    validate_git_ref_name,
    validate_pr_number,
    validate_repo_path,
)
from ..verification.panel import (
    expected_panel_lane_ids,
    explicit_verify_verdict,
    load_panel_lanes,
    local_branch_verification_status,
    parse_json_dict,
    parse_panel_tag,
    summarize_panel,
    valid_mechanical_checks_receipt,
    verdict_bucket,
)
from ..verification.formal import validate_mechanical_verify_receipt
from ..foundation.vocabulary import (
    BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY,
    INACTIVE_CARD_STATUSES,
    LAND_METHODS,
    VERIFY_PHASES,
    canonical_or_legacy,
    contains_holdout_reference,
    scrub_loosening_hints,
)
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
    verify_patch_continuity,
)
from .forge import FORGE_ERRORS, entry_checkout, is_github, repo_forge, repo_forge_id, repo_identity
from .pr_gate import (
    comment_id,
    enqueue_gate_hold,
    inspect_forge_gate,
    inspect_pr_gate,
    record_change_gate,
    record_gate_row,
)
from .registry import registered_checkout
from .worktrees import release_local_branch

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


def record_land(
    repo_spec: str, change_id: Any, res: dict[str, Any], *,
    expected_head_sha: Optional[str], method: Optional[str], delete_branch: bool, allow_patch_continuity: bool,
    allow_stacked_merge: bool, workstream: Optional[str], card_id: Optional[str], actor: Optional[str],
    countersign_decision_id: Optional[str] = None, reconciled: bool = False,
    reconcile_guard: Optional[Callable[[sqlite3.Connection], None]] = None,
) -> Optional[dict[str, Any]]:
    """One durable ``land_change`` row (merged / queued / refused) for a change number or a local branch: the
    landed exact head, the ``landed_sha`` it produced, the method and whether the branch was deleted (kept
    branches stay traceable through this row). A landing accepted through an owner countersign adds
    ``countersigned`` / ``countersign_decision_id``; an out-of-band merge settled by one also adds ``reconciled``.
    Returns the row, or ``None`` when it could not be recorded; a ``reconciled`` row is `_record_reconciled_land`,
    whose ``reconcile_guard`` runs (and may raise) inside its write transaction."""
    if res.get("merged"):
        result = "merged"
    elif res.get("queued"):
        result = "queued"
    else:
        result = "refused"
    label = f"Change {change_id}" if isinstance(change_id, str) else f"Change #{int(change_id)}"
    gate = res.get("gate")
    if not isinstance(gate, dict):
        gate = {}
    if result == "refused" and gate.get("is_stacked") and not allow_stacked_merge:
        why = f"Refused stacked {label} on {gate.get('base_branch')!r}: merge the stack bottom-up and restack"
    else:
        why = str(res.get("error") or f"{label} {result}")
    used_method = res.get("method") or method
    evidence = {
        "change_id": change_id if isinstance(change_id, str) else int(change_id),
        "repo": res.get("repo") or gate.get("repo") or _canonical_repo(repo_spec),
        "head_sha": res.get("head_sha") or gate.get("head_sha"),
        "expected_head_sha": expected_head_sha,
        "landed_sha": res.get("landed_sha"),
        # An unresolved (invalid) method records None; never echo caller text into evidence.
        "method": used_method if used_method in LAND_METHODS else None,
        "delete_branch": bool(delete_branch),
        "merged": bool(res.get("merged")),
        "url": res.get("url"),
        # A local branch's destination settles its delivery unit (`trail.merged_prs_from_trail`).
        **({"base_branch": res.get("base_branch") or gate.get("base_branch")} if isinstance(change_id, str) else {}),
        # Overrides are logged only when used so trail audits can flag them.
        **({"allow_stacked_merge": True} if allow_stacked_merge else {}),
        **({"allow_patch_continuity": True} if allow_patch_continuity else {}),
        **({"countersigned": True, "countersign_decision_id": countersign_decision_id}
           if countersign_decision_id else {}),
        **({"reconciled": True} if reconciled else {}),
    }
    context: dict[str, Any] = {"result": result, "workstream": workstream, "card_id": card_id, "actor": actor}
    if reconciled:
        return _record_reconciled_land(repo_spec, change_id, scrub_loosening_hints(why, f"{label} {result}")[:500],
                                       evidence, guard=reconcile_guard, **context)
    row = record_gate_row("land_change", phase="merge", repo_spec=repo_spec, why=why, fallback=f"{label} {result}",
                          evidence=evidence, **context)
    if result == "refused" and not isinstance(change_id, str):
        target = {**gate, "repo": gate.get("repo") or _canonical_repo(repo_spec), "pr_number": int(change_id)}
        enqueue_gate_hold(repo_spec, target, decision="land_change", result=result, reason=why)
    return row


def _record_reconciled_land(
    repo_spec: str, change_id: Any, why: str, evidence: dict[str, Any], *, result: str, workstream: Optional[str],
    card_id: Optional[str], actor: Optional[str], guard: Optional[Callable[[sqlite3.Connection], None]] = None,
) -> dict[str, Any]:
    """The one merged ``land_change`` row settling an out-of-band merge: ``guard`` runs, the existing merged row of
    (repo, Change) is looked up and the new one appended in a single write transaction, so concurrent reconciliations
    converge on one row. Never best-effort: ``sqlite3.Error`` / ``OSError`` and ``guard``'s errors propagate."""
    def existing(conn: sqlite3.Connection) -> Optional[str]:
        if guard is not None:
            guard(conn)
        return (merged_landing(conn, evidence["repo"], change_id) or {}).get("id")

    row, _ = log_decision_once(
        "land_change", existing=existing,
        repo_slug=str(repo_spec or ""), phase="merge", why=why, evidence=evidence, result=result,
        workstream=workstream or "", card_id=card_id or "", actor=actor or "orchestrator",
    )
    return row


def merge_pr(
    repo_spec: str,
    pr_number: int,
    *,
    expected_head_sha: Optional[str] = None,
    method: Optional[str] = None,
    delete_branch: bool = True,
    workstream: Optional[str] = None,
    allow_patch_continuity: bool = False,
    allow_stacked_merge: bool = False,
    check_trunk_drift: bool = True,
    fetch: bool = False,
    record_trail: bool = True,
    card_id: Optional[str] = None,
    actor: str = "orchestrator",
) -> dict[str, Any]:
    """Merge a verified GitHub PR; with ``record_trail`` append one ``land_change`` row (merged/queued/refused).

    The internal gate inspection never records its own ``change_gate`` row. See ``_merge_pr``.
    A blank ``workstream`` is inferred read-only from ``kanban.db`` (see ``_resolve_merge_trail_context``)
    for both the trail row and the merge metrics snapshot. An omitted ``method`` resolves through
    ``resolve_merge_method``; an invalid one refuses with zero ``gh`` calls.
    """
    if not isinstance(pr_number, int):
        raise ValueError(f"pr_number must be a positive integer; got {pr_number!r}")
    pr_number = validate_pr_number(pr_number)
    workstream, card_id = _resolve_merge_trail_context(repo_spec, pr_number, workstream=workstream, card_id=card_id)
    outcome = _validate_expected_head_or_refuse(expected_head_sha)
    if isinstance(outcome, str) or outcome is None:
        expected_head_sha = outcome
        outcome = _resolve_merge_method_or_refuse(repo_spec, method)
    resolved = outcome if isinstance(outcome, str) else None
    res = outcome if isinstance(outcome, dict) else _merge_pr(
        repo_spec, pr_number, expected_head_sha=expected_head_sha, method=resolved, delete_branch=delete_branch,
        workstream=workstream, allow_patch_continuity=allow_patch_continuity, allow_stacked_merge=allow_stacked_merge,
        check_trunk_drift=check_trunk_drift, fetch=fetch,
    )
    if record_trail:
        record_land(
            repo_spec, pr_number, res, expected_head_sha=expected_head_sha if res.get("check") != "expected_head_sha"
            else None, method=resolved, delete_branch=bool(delete_branch),
            allow_patch_continuity=bool(allow_patch_continuity), allow_stacked_merge=bool(allow_stacked_merge),
            workstream=workstream, card_id=card_id, actor=actor,
            countersign_decision_id=res.get("countersign_decision_id"),
        )
    return res


def _validate_expected_head_or_refuse(expected_head_sha: Any) -> Optional[str] | dict[str, Any]:
    """``None`` (not pinned), the strict full lowercase SHA, or a refusal for a blank, padded, partial or non-hex
    ``expected_head_sha`` (never stripped or coerced)."""
    if expected_head_sha is None:
        return None
    try:
        return validate_full_sha(expected_head_sha)
    except ValueError as exc:
        return {"ok": False, "merged": False, "queued": False, "refused": True, "check": "expected_head_sha",
                "error": str(exc)}


TaskRuns = Sequence[tuple[Mapping[str, Any], Sequence[Mapping[str, Any]]]]


def _card_pr_matches(task: Mapping[str, Any], runs: Sequence[Mapping[str, Any]], repo: str, number: int) -> bool:
    try:
        pr, _local = card_targets(dict(task), [dict(r) for r in runs])
    except (TypeError, ValueError):
        return False  # malformed run metadata names no PR
    return pr is not None and bool(pr) and str(pr.get("repo") or "").lower() == repo and pr.get("number") == number


def _created_at(task: Mapping[str, Any]) -> float:
    ts = task.get("created_at")
    return float(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) and ts == ts else 0.0


def _newest_card_id(tasks: Sequence[Mapping[str, Any]]) -> Optional[str]:
    if not tasks:
        return None
    newest = max(tasks, key=lambda t: (_created_at(t), str(t.get("id") or "")))
    return str(newest.get("id") or "") or None


def infer_merge_trail_context(repo: str, pr_number: int, task_runs: TaskRuns) -> tuple[Optional[str], Optional[str]]:
    """Pure: ``(workstream, card_id)`` of the Kanban cards targeting ``repo#pr_number``.

    Fails closed to ``(None, None)`` unless exactly one distinct non-empty workstream matches. ``card_id``
    is the newest matching ``implement`` card, else the newest matching card (``created_at``, then id).
    """
    if not isinstance(repo, str) or not repo.strip() or isinstance(pr_number, bool) or not isinstance(pr_number, int):
        return None, None
    if pr_number < 1:
        return None, None
    target = repo.strip().lower()
    matches = [
        t for t, runs in task_runs
        if isinstance(t.get("workstream"), str) and t["workstream"].strip() and _card_pr_matches(t, runs, target, pr_number)
    ]
    workstreams = {task_workstream(t) for t in matches}
    if len(workstreams) != 1:
        return None, None
    impls = [t for t in matches if classify_phase(dict(t)) == "build"]
    return workstreams.pop(), _newest_card_id(impls) or _newest_card_id(matches)


_INFER_TASK_COLUMNS = ("id", "title", "workstream", "skills", "body", "result", "created_at")


def _load_kanban_cards_for_pr_inference(db_path: Optional[Path] = None) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """Read-only ``(task, runs)`` pairs for workstream-tagged cards; ``[]`` when the board is absent or unreadable."""
    try:
        conn = open_kanban_ro(db_path if db_path is not None else resolve_kanban_db_path())
        if conn is None:
            return []
        with closing(conn):
            cols = select_list(_INFER_TASK_COLUMNS, table_columns(conn, "tasks"))
            tasks = [dict(r) for r in conn.execute(
                f"SELECT {cols} FROM tasks WHERE {KANBAN_WORKSTREAM_COLUMN} IS NOT NULL AND TRIM({KANBAN_WORKSTREAM_COLUMN}) != ''"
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
    repo_spec: str, pr_number: int, *, workstream: Optional[str], card_id: Optional[str],
) -> tuple[Optional[str], Optional[str]]:
    """Explicit ``workstream`` wins unchanged; a blank one is inferred read-only from ``kanban.db`` or left unset."""
    if isinstance(workstream, str) and workstream.strip():
        return workstream, card_id
    repo = _canonical_repo(repo_spec)
    if repo is None or isinstance(pr_number, bool) or not isinstance(pr_number, int):
        return workstream, card_id
    inferred_workstream, inferred_card = infer_merge_trail_context(repo, pr_number, _load_kanban_cards_for_pr_inference())
    if inferred_workstream is None:
        return workstream, card_id
    keep = isinstance(card_id, str) and card_id.strip()
    return inferred_workstream, card_id if keep else inferred_card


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


def _merge_commit_sha(commit: Any) -> Optional[str]:
    oid = commit.get("oid") if isinstance(commit, dict) else None
    return oid.lower() if isinstance(oid, str) and is_full_sha(oid) else None


def _merge_confirmed(
    repo_spec: str, gate: dict[str, Any], live: dict[str, Any], base_result: dict[str, Any], *,
    workstream: Optional[str],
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
        workstream=workstream,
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
        "landed_sha": _merge_commit_sha(live.get("mergeCommit")),
        "local_synced": local_synced,
        "local_sync_note": local_sync_note,
        "metrics_snapshot_id": (snapshot or {}).get("id"),
    }


def _run_gh_merge(
    gate: dict[str, Any], pr_number: int, method: str, delete_branch: bool, host: Optional[str] = None,
) -> subprocess.CompletedProcess[str]:
    """`gh pr merge` always pinned with ``--match-head-commit`` to the live full head SHA (``ValueError`` when the
    gate carries none: the merge is never sent unpinned)."""
    verified_sha = validate_full_sha(gate.get("head_sha"), "live head_sha")
    flag = {"squash": "--squash", "merge": "--merge", "rebase": "--rebase"}[method]
    args = ["pr", "merge", str(int(pr_number)), "--repo", gh_repo_arg(str(gate["repo"]), host), flag]
    if delete_branch:
        args.append("--delete-branch")
    args.extend(["--match-head-commit", verified_sha])
    return _facade._run_gh(args, **gh_call_kwargs(host, timeout=60))


# --- fail-closed Verify / Panel state for a PR (read-only kanban.db + trail.db) --------------------------------

_VERIFY_CARD_COLUMNS = ("id", "title", "status", "workstream", "skills", "body", "result", "created_at")
_LANE_KEYS = {"code": ("verify_code_task_id", "verify_diff_task_id"),
              "behavior": ("verify_behavior_task_id", "verify_blackbox_task_id")}
CardRuns = list[tuple[dict[str, Any], list[dict[str, Any]]]]


def _read_verify_cards() -> Optional[CardRuns]:
    """Every Verification card on the board (never filtered by a caller-supplied workstream) with its runs; ``[]``
    without a board, ``None`` when the board cannot be read (fail closed). Strictly read-only."""
    try:
        conn = open_kanban_ro(resolve_kanban_db_path(), strict=True)
        if conn is None:
            return []
        with closing(conn):
            available = table_columns(conn, "tasks", strict=True)
            if not available:
                return []
            cols = select_list(_VERIFY_CARD_COLUMNS, available)
            tasks = [t for t in (dict(r) for r in conn.execute(f"SELECT {cols} FROM tasks"))
                     if classify_phase(t) in VERIFY_PHASES]
            runs = load_runs_by_task(conn, [t["id"] for t in tasks]) if tasks else {}
    except (sqlite3.Error, OSError):
        return None
    return [(t, runs.get(t["id"], [])) for t in tasks]


def _latest_spawn_verify(full_repo: str, pr_number: int) -> tuple[bool, Optional[dict[str, Any]]]:
    """``(readable, newest active spawn_verify row for the PR across every workstream)`` from `trail.db` (read-only)."""
    try:
        return True, find_active_spawn_verify(full_repo, pr_number)
    except sqlite3.OperationalError as exc:
        # A `trail.db` whose schema is not created yet holds no rows (deliberately narrow: any other error refuses).
        return (True, None) if str(exc).startswith("no such table") else (False, None)
    except (sqlite3.Error, OSError, ValueError):
        return False, None


def _card_verdict_refusal(task: Mapping[str, Any], runs: list[dict[str, Any]]) -> Optional[str]:
    verdict = verdict_bucket(explicit_verify_verdict(runs))
    if task.get("status") == "done" and verdict == "pass":
        return None
    return f"Verify card {task.get('id')} is {task.get('status') or 'unknown'} with verdict {verdict or 'none'}"


def _roster_lane_ids(evidence: Mapping[str, Any]) -> list[str]:
    """Non-empty string Code / Behavior Check task ids recorded in the active row's ``panel_lanes`` (deduplicated)."""
    lanes = evidence.get("panel_lanes")
    ids = [lane[key].strip() for lane in (lanes if isinstance(lanes, list) else []) if isinstance(lane, dict)
           for key in (*_LANE_KEYS["code"], *_LANE_KEYS["behavior"])
           if isinstance(lane.get(key), str) and lane[key].strip()]
    return list(dict.fromkeys(ids))


@dataclass(frozen=True)
class VerifyOutcome:
    """The Verify / Panel decision for one Change: ``refusal`` (``None`` when it passes or there is no state) and,
    only when that refusal is solely a rejected / inconclusive verdict or panel consensus, its countersignable failing
    set: failing Code / Behavior Check ``verdicts`` (card id -> ``reject`` / ``inconclusive``) or the failing
    ``panel_id`` with its ``panel_consensus``, the round's recorded head and the failing cards' Workstreams. ``hold``
    names a Mechanical Verification failure that no countersign covers (the outcome then carries no failing set)."""

    refusal: Optional[str]
    hold: Optional[str] = None
    verdicts: Mapping[str, str] = dataclass_field(default_factory=dict)
    panel_id: Optional[str] = None
    panel_consensus: Optional[str] = None
    round_head_sha: Optional[str] = None
    workstreams: tuple[str, ...] = ()

    @property
    def failing_card_ids(self) -> list[str]:
        return sorted(self.verdicts)

    @property
    def countersignable(self) -> bool:
        return self.refusal is not None and (bool(self.verdicts) or self.panel_id is not None)


def _panel_outcome(panel_id: str, evidence: Mapping[str, Any]) -> VerifyOutcome:
    """Fail-closed consensus over the roster of the active ``spawn_verify`` row itself (never re-queried); only a
    complete roster whose every lane is done can be a countersignable ``reject`` / ``inconclusive``."""
    lanes = load_panel_lanes(resolve_kanban_db_path(), panel_ids=[panel_id]).get(panel_id, [])
    expected = _roster_lane_ids(evidence)
    if not expected:
        return VerifyOutcome(f"Verification panel {panel_id} has no recorded lane roster; consensus cannot be proven")
    summary = summarize_panel(panel_id, lanes, expected_lane_ids=expected)
    consensus = summary.get("consensus")
    if consensus == "pass" and summary.get("merge_allowed") is True:
        return VerifyOutcome(None)
    refusal = f"Verification panel {panel_id} consensus is {consensus}: {summary.get('reason')}"
    if consensus not in COUNTERSIGN_VERDICTS or summary.get("missing_lane_ids") \
            or summary.get("completed_count") != summary.get("lane_count"):
        return VerifyOutcome(refusal)
    workstreams = sorted({str(lane["workstream"]) for lane in lanes if lane.get("workstream")})
    return VerifyOutcome(refusal, panel_id=panel_id, panel_consensus=str(consensus), workstreams=tuple(workstreams))


def _failing_bucket(task: Mapping[str, Any], runs: list[dict[str, Any]]) -> Optional[str]:
    """``reject`` / ``inconclusive`` for a ``done`` card with that explicit verdict, else ``None``."""
    bucket = verdict_bucket(explicit_verify_verdict(runs))
    return bucket if task.get("status") == "done" and bucket in COUNTERSIGN_VERDICTS else None


def _standard_round_outcome(evidence: Mapping[str, Any], cards: CardRuns) -> VerifyOutcome:
    """Every card the newest standard round spawned is ``done`` with an explicit ``pass`` (Behavior Check only when
    a Mechanical Checks receipt did not replace it); the first refusal in lane order decides the message, and the
    round is countersignable only when every non-passing lane is a done ``reject`` / ``inconclusive``."""
    by_id = {str(t["id"]): (t, runs) for t, runs in cards}
    lanes = ["code"] if evidence.get("blackbox_mode") in BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY else ["code", "behavior"]
    refusals: list[str] = []
    verdicts: dict[str, str] = {}
    workstreams: set[str] = set()
    for lane in lanes:
        task_id = next((evidence[k] for k in _LANE_KEYS[lane] if evidence.get(k)), None)
        if task_id is None or str(task_id) not in by_id:
            refusals.append(f"Verification is incomplete: the {lane} check card {task_id or '(none)'} was not found")
            continue
        task, runs = by_id[str(task_id)]
        refusal = _card_verdict_refusal(task, runs)
        bucket = _failing_bucket(task, runs) if refusal is not None else None
        if bucket is not None:
            verdicts[str(task_id)] = bucket
            workstreams.add(task_workstream(task))
        refusals.extend([refusal] if refusal is not None else [])
    if not refusals:
        return VerifyOutcome(None)
    if len(verdicts) != len(refusals):
        return VerifyOutcome(refusals[0])
    if lanes == ["code"] and not _replaces_behavior_check(evidence):
        return VerifyOutcome(f"{refusals[0]}; the Mechanical Checks receipt replacing its Behavior Check is missing, "
                             "malformed or not passing")
    return VerifyOutcome(refusals[0], verdicts=verdicts, workstreams=tuple(sorted(workstreams - {""})))


def _replaces_behavior_check(ev: Mapping[str, Any]) -> bool:
    """Whether a ``mechanical_only`` round's evidence names no Behavior Check card and carries a passing
    `valid_mechanical_checks_receipt` (canonical ``mechanical_checks_receipt``, else legacy ``layer_a_receipt``)."""
    return (_first_id(ev, (*_LANE_KEYS["behavior"], "behavior_card_id", "blackbox_card_id")) is None
            and valid_mechanical_checks_receipt(canonical_or_legacy(ev, "mechanical_checks_receipt", "layer_a_receipt")))


_LEGACY_REQUIRED_PHASES = (("verify-code", "Code Check"), ("verify-behavior", "Behavior Check"))


def _newest_per_phase_refusal(cards: CardRuns) -> Optional[str]:
    """Legacy (no ``spawn_verify`` roster): both a Code Check and a Behavior Check are required, and the newest card
    of each must be ``done`` with an explicit ``pass``. Every card tied at a phase's newest ``created_at`` must pass:
    random task ids never order cards created in the same second."""
    for phase, label in _LEGACY_REQUIRED_PHASES:
        phase_cards = [c for c in cards if classify_phase(c[0]) == phase]
        if not phase_cards:
            return f"Verification is incomplete: no {label} card was found for this PR"
        newest_at = max(_created_at(task) for task, _ in phase_cards)
        for task, runs in sorted(phase_cards, key=lambda c: str(c[0].get("id") or "")):
            refusal = _card_verdict_refusal(task, runs) if _created_at(task) == newest_at else None
            if refusal is not None:
                return refusal
    return None


def _card_panel_ids(cards: CardRuns) -> list[str]:
    """Sorted Verification panel ids stamped on ``cards`` (`parse_panel_tag`)."""
    return sorted({str(tag["panel_id"]) for t, _ in cards if (tag := parse_panel_tag(t.get("body"))) is not None})


HeadBinding = Callable[[Any], Optional[str]]


def _verified_head_refusal(
    recorded: Any, *, live_head: Optional[str], allow_patch_continuity: bool, cwd: Optional[Path],
    base_branch: Optional[str],
) -> Optional[str]:
    """Why a Verify verdict recorded for head ``recorded`` cannot vouch for the live PR head (``None`` when it can,
    or when nothing is recorded). A different head passes only with ``allow_patch_continuity`` and a local
    `git patch-id --stable` proof that it carries the identical verified patch."""
    if not isinstance(recorded, str) or not recorded.strip() or not live_head:
        return None
    verified, live = recorded.strip().lower(), str(live_head).lower()
    if verified == live:
        return None
    mismatch = f"the verdict was recorded for head {verified} but the live PR head is {live}"
    if not allow_patch_continuity:
        return f"{mismatch}; re-verify, or pass allow_patch_continuity=True for a mechanical rebase"
    if cwd is None:
        return f"{mismatch}; patch continuity needs a registered local checkout"
    base_ref = f"origin/{base_branch}" if base_branch else None
    continuity = verify_patch_continuity(cwd, verified, live, base_ref=base_ref)
    if continuity.get("continuous") is True:
        return None
    return f"{mismatch}; patch continuity not proven: {continuity.get('reason') or continuity.get('error')}"


def _run_head_sha(runs: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """Full ``head_sha`` of the latest run, the one ``explicit_verify_verdict`` reads (never an earlier run's)."""
    meta = runs[-1].get("metadata") if runs else None
    try:
        meta = json.loads(meta) if isinstance(meta, str) else meta
    except ValueError:
        return None
    sha = meta.get("head_sha") if isinstance(meta, dict) else None
    return str(sha) if is_full_sha(sha) else None


# shortcut: mirrors the private, formal-pinned `verification._card_header_block` (pinned by a parity test);
# export a public helper from verification.py at its next formal sync and import that instead.
_SECTION_HEADING_RE = re.compile(r"^[ \t]*##(?:[ \t]|$)", re.MULTILINE)
_UNTRUSTED_HEADING_RE = re.compile(
    r"[ \t]*##[ \t]+(?:Request|Unit|Brief|Description|Problem|Instructions|Prior Institutional Memory)", re.IGNORECASE
)
_EXPECTED_HEAD_LABEL = "- Expected HEAD SHA:"


def _card_header(body: Any) -> str:
    """The orchestrator-written card header: everything before the first ``##`` heading after the leading one
    (``""`` for non-strings or a body opening with a free-text heading)."""
    if not isinstance(body, str):
        return ""
    text = body.replace("\r\n", "\n").replace("\r", "\n")
    if _UNTRUSTED_HEADING_RE.match(text):
        return ""
    cut = next((m.start() for m in _SECTION_HEADING_RE.finditer(text) if m.start() > 0), len(text))
    return text[:cut]


def _header_expected_head(body: Any) -> tuple[bool, Optional[str]]:
    """``(stamped, sha)`` from the trusted header's ``- Expected HEAD SHA:`` lines only: ``(False, None)`` when
    there are none, the one lowercased full SHA they all name, else ``(True, None)`` (malformed or conflicting)."""
    values = [line.strip()[len(_EXPECTED_HEAD_LABEL):].strip() for line in _card_header(body).splitlines()
              if line.strip().startswith(_EXPECTED_HEAD_LABEL)]
    if not values:
        return False, None
    shas = {v[1:-1].lower() if len(v) > 2 and v[0] == v[-1] == "`" else v.lower() for v in values}
    sha = shas.pop() if len(shas) == 1 else None
    return True, sha if is_full_sha(sha) else None


def _legacy_card_head_refusal(
    task: Mapping[str, Any], runs: Sequence[Mapping[str, Any]], bind: HeadBinding,
) -> Optional[str]:
    """A header ``- Expected HEAD SHA:`` stamp binds the card (malformed or conflicting stamps refuse); an
    unstamped card binds its latest run's ``head_sha``, and one recording neither stays accepted."""
    stamped, head = _header_expected_head(task.get("body"))
    if stamped and head is None:
        return f"Verify card {task.get('id')}: ambiguous or malformed Expected HEAD SHA stamp in card header"
    refusal = bind(head if stamped else _run_head_sha(runs))
    return f"Verify card {task.get('id')}: {refusal}" if refusal is not None else None


def _legacy_head_refusal(cards: CardRuns, bind: HeadBinding) -> Optional[str]:
    """Each phase's newest legacy Code / Behavior Check that records a head must vouch for the live PR head."""
    for phase, _label in _LEGACY_REQUIRED_PHASES:
        phase_cards = [c for c in cards if classify_phase(c[0]) == phase]
        newest_at = max((_created_at(task) for task, _ in phase_cards), default=None)
        for task, runs in phase_cards:
            refusal = _legacy_card_head_refusal(task, runs, bind) if _created_at(task) == newest_at else None
            if refusal is not None:
                return refusal
    return None


def _recorded_head(value: Any) -> Optional[str]:
    return value.strip().lower() if isinstance(value, str) and value.strip() else None


def _active_round_outcome(row: Mapping[str, Any], cards: CardRuns, bind: HeadBinding) -> VerifyOutcome:
    evidence = row["evidence"]
    panel_id = evidence.get("panel_id")
    verdict = _panel_outcome(str(panel_id), evidence) if panel_id else _standard_round_outcome(evidence, cards)
    if verdict.refusal is not None:
        return replace(verdict, round_head_sha=_recorded_head(evidence.get("head_sha")))
    head = bind(evidence.get("head_sha"))
    return VerifyOutcome(f"Verification round: {head}" if head is not None else None)


def _head_binding(
    live_head: Optional[str], *, allow_patch_continuity: bool, cwd: Optional[Path], base_branch: Optional[str],
) -> HeadBinding:
    def bind(recorded: Any) -> Optional[str]:
        return _verified_head_refusal(recorded, live_head=live_head, allow_patch_continuity=allow_patch_continuity,
                                      cwd=cwd, base_branch=base_branch)
    return bind


def verify_state_refusal(
    full_repo: str, pr_number: int, *, head_sha: Optional[str] = None, allow_patch_continuity: bool = False,
    cwd: Optional[Path] = None, base_branch: Optional[str] = None,
) -> Optional[str]:
    """`verify_state_outcome`'s ``refusal`` alone."""
    return verify_state_outcome(full_repo, pr_number, head_sha=head_sha, allow_patch_continuity=allow_patch_continuity,
                                cwd=cwd, base_branch=base_branch).refusal


def verify_state_outcome(
    full_repo: str, pr_number: int, *, head_sha: Optional[str] = None, allow_patch_continuity: bool = False,
    cwd: Optional[Path] = None, base_branch: Optional[str] = None,
) -> VerifyOutcome:
    """Why existing Verify / Panel state for ``full_repo#pr_number`` forbids a merge, or ``None`` when there is none
    or it passes. Cards and ``spawn_verify`` rows are matched by the PR identity alone, never by a caller workstream.
    Any active Verification card is pending; the newest active ``spawn_verify`` round decides (a panel by
    fail-closed consensus over its recorded roster, a standard pair by each card's explicit verdict). Without an
    active round, panel-stamped cards refuse (no roster proves consensus) and unpaneled legacy cards need the newest
    Code Check and Behavior Check (whatever their status) to be ``done`` passes; no matching cards at all is no
    state. A verdict that records a head SHA (the round's ``head_sha``, a legacy card's stamp or run metadata) must
    match the live ``head_sha`` unless ``allow_patch_continuity`` proves a mechanical rebase in ``cwd``. Unreadable
    state refuses. Strictly read-only. Only the newest active round's rejected / inconclusive verdict or consensus
    carries a countersignable failing set (`VerifyOutcome`); every other refusal carries none."""
    cards = _read_verify_cards()
    readable, row = _latest_spawn_verify(full_repo, pr_number)
    if cards is None or not readable:
        return VerifyOutcome("Verification state for this PR could not be read; refusing to merge")
    key = full_repo.lower()
    mine = [(t, r) for t, r in cards if _card_pr_matches(t, r, key, pr_number)]
    active = sorted(str(t["id"]) for t, _ in mine if t.get("status") not in INACTIVE_CARD_STATUSES)
    if active:
        return VerifyOutcome(f"Verification is pending: card(s) {', '.join(active)} are still active")
    bind = _head_binding(head_sha, allow_patch_continuity=allow_patch_continuity, cwd=cwd, base_branch=base_branch)
    if row is not None:
        outcome = _active_round_outcome(row, mine, bind)
        refs = _receipt_refs(row["evidence"], [r for t, r in mine if str(t["id"]) in _round_card_ids(row["evidence"])])
        return _mechanical_verify_hold(outcome, full_repo, pr_number, live_head=head_sha, base_branch=base_branch,
                                       refs=refs, workstreams=(str(row.get("workstream") or ""), *outcome.workstreams))
    panels = _card_panel_ids(mine)
    if panels:
        return VerifyOutcome(f"Verification panel(s) {', '.join(panels)} have no active spawn_verify roster for this "
                             "PR; consensus cannot be proven")
    if not mine:
        return VerifyOutcome(None)
    return VerifyOutcome(_newest_per_phase_refusal(mine) or _legacy_head_refusal(mine, bind))


_RECEIPT_REF_KEYS = ("mechanical_verify_decision_id", "phase_3a_decision_id", "mechanical_verify_receipt")


def _round_card_ids(evidence: Mapping[str, Any]) -> set[str]:
    """Every Code / Behavior Check card id a round's evidence names (standard lanes and panel roster)."""
    keys = (*_LANE_KEYS["code"], *_LANE_KEYS["behavior"])
    return {str(evidence[k]) for k in keys if evidence.get(k) is not None} | set(_roster_lane_ids(evidence))


def _receipt_refs(evidence: Mapping[str, Any], card_runs: Sequence[list[dict[str, Any]]]) -> list[str]:
    """Every Mechanical Verification receipt id a round references: on its own evidence or on its cards' latest run
    metadata (an embedded receipt object is not a reference; any other non-null value is, so a malformed one fails)."""
    sources = [evidence, *(parse_json_dict(runs[-1].get("metadata")) for runs in card_runs if runs)]
    return sorted({str(src[k]) for src in sources for k in _RECEIPT_REF_KEYS
                   if src.get(k) is not None and not isinstance(src[k], Mapping)})


def _receipt_integrity(full_repo: str, change_id: Any, heads: Sequence[str], base_branch: Optional[str],
                       refs: Sequence[str], workstreams: Sequence[str]) -> Optional[str]:
    """Why the Mechanical Verification receipts a round references (or any receipt row of its Workstreams or repo)
    forbid a countersign: unreadable `trail.db` or evidence, or a referenced receipt that is missing, superseded or
    not a passing receipt for this exact target at one of ``heads``; ``None`` otherwise."""
    found = mechanical_verify_rows(refs, repo=full_repo, workstreams=workstreams)
    if found is None:
        return "the Mechanical Verification receipts could not be read"
    referenced, unreadable = found
    if unreadable:
        return f"Mechanical Verification receipt(s) {', '.join(sorted(unreadable))} have unreadable evidence"
    target: dict[str, Any] = {"branch": change_id} if isinstance(change_id, str) else {"pr_number": change_id}
    mode = "local" if isinstance(change_id, str) else "pr"
    for ref in refs:
        row = referenced.get(ref)
        if row is None or row["evidence"] is None or row.get("is_superseded") is not False or not any(
                validate_mechanical_verify_receipt(row["evidence"], target_mode=mode, head_sha=head,
                                                   base_branch=base_branch, **target)[0] for head in heads):
            return "a Mechanical Verification receipt the round references is missing, superseded or not passing"
    return None


def _failing_receipt(full_repo: str, change_id: Any, head: str, base_branch: Optional[str]) -> Optional[str]:
    """Why the latest Mechanical Verification receipts of (repo, Change) at ``head`` (one per workstream and unit)
    forbid a countersign: unreadable, superseded, or not a passing receipt for exactly that target; ``None`` when
    every one passes or there is none."""
    target: dict[str, Any] = {"branch": change_id} if isinstance(change_id, str) else {"pr_number": change_id}
    try:
        rows = latest_mechanical_verify_receipts(full_repo, change_id, head)
    except ValueError:
        rows = None
    if rows is None:
        return f"the Mechanical Verification receipts at {head} could not be read"
    for row in rows:
        if row.get("is_superseded") is not False or not validate_mechanical_verify_receipt(
                row["evidence"], target_mode="local" if isinstance(change_id, str) else "pr", head_sha=head,
                base_branch=base_branch, **target)[0]:
            return f"the latest Mechanical Verification receipt {row['id']} at {head} does not pass"
    return None


def _mechanical_verify_hold(
    outcome: VerifyOutcome, full_repo: str, change_id: Any, *, live_head: Optional[str], base_branch: Optional[str],
    refs: Sequence[str] = (), workstreams: Sequence[str] = (),
) -> VerifyOutcome:
    """``outcome`` without its failing set (and with a ``hold``) when a Mechanical Verification receipt the round
    references (``refs``) or any receipt of its ``workstreams`` / repo is unusable (`_receipt_integrity`), or a latest
    exact-target receipt at the live or the round's head fails: a countersign never covers a Mechanical Verification
    failure."""
    if not outcome.countersignable:
        return outcome
    heads = [str(h).lower() for h in dict.fromkeys(h for h in (live_head, outcome.round_head_sha) if is_full_sha(h))]
    integrity = _receipt_integrity(full_repo, change_id, heads, base_branch, refs, workstreams)
    for why in (integrity, *(_failing_receipt(full_repo, change_id, head, base_branch) for head in heads)):
        if why is not None:
            return VerifyOutcome(outcome.refusal, hold=f"A countersign never covers a Mechanical Verification "
                                 f"failure: {why}", round_head_sha=outcome.round_head_sha)
    return outcome


def _held_refusal(outcome: VerifyOutcome) -> Optional[str]:
    return f"{outcome.refusal}; {outcome.hold}" if outcome.hold else outcome.refusal


def countersign_acceptance(
    outcome: VerifyOutcome, *, full_repo: str, change_id: Any, live_head: Optional[str], bind: HeadBinding,
) -> Optional[str]:
    """The id of the newest unsuperseded owner ``countersign_rejection`` covering ``outcome``'s failing set, pinned
    to the round's head and to ``live_head`` (or, through ``bind``, to a head proven rebase-equivalent to it);
    ``None`` when there is none, the outcome is not countersignable or `trail.db` is unreadable (fail closed)."""
    if not outcome.countersignable or not is_full_sha(live_head):
        return None
    try:
        rows = find_countersigns(full_repo, change_id) or []
    except ValueError:
        return None
    for row in rows:
        head = row["evidence"].get("head_sha")
        if outcome.round_head_sha is not None and _recorded_head(head) != outcome.round_head_sha:
            continue
        if countersign_covers(row, repo=full_repo, change_id=change_id, head_sha=head,
                              failing_card_ids=outcome.failing_card_ids, panel_id=outcome.panel_id) \
                and bind(head) is None:
            return str(row["id"])
    return None


def _verify_gate(
    full_repo: str, change_id: int, *, live_head: str, allow_patch_continuity: bool, cwd: Optional[Path],
    base_branch: Optional[str],
) -> tuple[Optional[str], Optional[str]]:
    """``(countersign id, refusal)`` of a numbered Change's Verify gate at ``live_head``: a refusal stands unless an
    owner countersign covers exactly its rejected / inconclusive failing set."""
    bind = _head_binding(live_head, allow_patch_continuity=allow_patch_continuity, cwd=cwd, base_branch=base_branch)
    outcome = verify_state_outcome(full_repo, change_id, head_sha=live_head,
                                   allow_patch_continuity=allow_patch_continuity, cwd=cwd, base_branch=base_branch)
    if outcome.refusal is None:
        return None, None
    accepted = countersign_acceptance(outcome, full_repo=full_repo, change_id=change_id, live_head=live_head, bind=bind)
    return (accepted, None) if accepted else (None, _held_refusal(outcome))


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
        "--json", "state,mergedAt,baseRefName,mergeCommit",
    ], **gh_call_kwargs(host))
    live: Any = None
    if readback.returncode == 0:
        try:
            live = json.loads(readback.stdout or "")
        except ValueError:
            live = None
    return live, readback


def _readback_merge_state(
    repo_spec: str, gate: dict[str, Any], pr_number: int, base_result: dict[str, Any], *, workstream: Optional[str],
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
        return _merge_confirmed(repo_spec, gate, live, base_result, workstream=workstream)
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
    workstream: Optional[str] = None,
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
    ``workstream`` (``metrics_snapshot_id``, ``None`` if the capture failed).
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
        merge_pinned=bool(expected_head_sha),
        source="land_change",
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
    _entry, cwd = registered_checkout(str(gate["repo"]))
    countersign_id, verify_refusal = _verify_gate(
        str(gate["repo"]), int(pr_number), live_head=str(gate["head_sha"]),
        allow_patch_continuity=allow_patch_continuity, cwd=cwd, base_branch=gate.get("base_branch"),
    )
    if verify_refusal is not None:
        return {"ok": False, "merged": False, "queued": False, "refused": True, "check": "verify_state",
                "error": f"PR #{int(pr_number)} failed the Verify gate: {verify_refusal}", "gate": gate}
    host = repo_host(get_repo(str(gate["repo"])))
    try:
        proc = _run_gh_merge(gate, pr_number, resolved, delete_branch, host)
    except ValueError as exc:
        return {"ok": False, "merged": False, "queued": False, "refused": True, "error": str(exc), "gate": gate}
    if proc.returncode != 0:
        return {
            "ok": False,
            "merged": False,
            "queued": False,
            "error": (proc.stderr or proc.stdout or f"gh merge exit {proc.returncode}").strip(),
            "gate": gate,
        }
    base_result = _merge_base_result(gate, resolved, delete_branch, expected_head_sha)
    if countersign_id:
        base_result.update(countersigned=True, countersign_decision_id=countersign_id)
    return _readback_merge_state(repo_spec, gate, pr_number, base_result, workstream=workstream, host=host)


_PR_URL_RE = re.compile(r"https://\S+/pull/(\d+)\b")
_PUBLISH_EVIDENCE_KEYS = (
    "repo", "branch", "base_branch", "head_sha", "expected_head_sha", "change_id", "url", "draft",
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
                    workstream: Optional[str], card_id: Optional[str], actor: Optional[str]) -> None:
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
        why = f"Published change {result.get('change_id')} at verified HEAD {result.get('head_sha')}"
    else:
        why = str(result.get("error") or f"publish {outcome}")
    # Sanitized independently of preflight so the row lands even when these fields were the bad input.
    record_transition(
        "publish_change",
        workstream=_trail_safe(workstream),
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
    workstream: Optional[str],
    card_id: Optional[str],
    actor: Optional[str],
) -> tuple[str, str, str, str, str, Optional[str]]:
    for field, value, optional in (
        ("repo", repo_spec, False), ("branch", branch, False), ("expected_head_sha", expected_head_sha, False),
        ("title", title, False), ("body", body, True), ("body_file", body_file, True),
        ("base_branch", base_branch, True), ("remote", remote, False),
        ("workstream", workstream, True), ("card_id", card_id, True),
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


_BODY_FILE_MAX_BYTES = 1024 * 1024
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _body_file_parts(body_file: str) -> list[str]:
    """The relative path components of a ``body_file`` confined to the checkout; ``ValueError`` for an absolute
    path, an empty / ``.`` / ``..`` component, a dotfile or dot-directory (``.env``, ``.ssh``, ``.git``) or a
    barrier-tainted path."""
    parts = body_file.split("/")
    if os.path.isabs(body_file) or "\\" in body_file or contains_holdout_reference(body_file):
        raise ValueError("body_file must be a relative, barrier-clean path inside the repository checkout")
    if any(part in ("", ".", "..") or part.startswith(".") for part in parts):
        raise ValueError("body_file must not contain empty, '.', '..' or hidden (dot-prefixed) path components")
    return parts


def _read_confined_body_file(cwd: Path, body_file: str) -> str:
    """UTF-8 text of the regular file ``body_file`` below ``cwd``, opened component by component relative to each
    parent descriptor with ``O_NOFOLLOW`` (a symlink at any component, a FIFO or a directory is refused)."""
    parts = _body_file_parts(body_file)
    walk = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _NOFOLLOW
    fds = [os.open(os.path.realpath(cwd), walk)]
    try:
        for name in parts[:-1]:
            fds.append(os.open(name, walk, dir_fd=fds[-1]))
        fds.append(os.open(parts[-1], os.O_RDONLY | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0), dir_fd=fds[-1]))
        if not stat.S_ISREG(os.fstat(fds[-1]).st_mode):
            raise ValueError("body_file is not a regular file")
        fh = os.fdopen(fds[-1], "rb")
        fds.pop()  # ownership moved to ``fh`` only once it exists
    finally:
        for fd in fds:
            os.close(fd)
    with fh:
        data = fh.read(_BODY_FILE_MAX_BYTES + 1)
    if len(data) > _BODY_FILE_MAX_BYTES:
        raise ValueError(f"body_file is larger than {_BODY_FILE_MAX_BYTES} bytes")
    return data.decode("utf-8")


def _publish_body_text(
    finish: _Finish, body: Optional[str], body_file: Optional[str], cwd: Path,
) -> tuple[str, Optional[dict[str, Any]]]:
    """The PR body: inline ``body``, or (CLI ``--body-file``) a regular non-symlink, non-hidden file confined to the
    registered checkout ``cwd`` (a relative path below it)."""
    if body_file is not None:
        if not (isinstance(body_file, str) and body_file.strip()):
            return "", finish("refused", "invalid_input", f"body_file must be a non-empty path; got {_echo(body_file)!r}")
        try:
            body_text = _read_confined_body_file(cwd, body_file)
        except (OSError, ValueError) as exc:
            return "", finish("refused", "body_file_unreadable",
                              f"cannot read body_file {_echo(body_file)!r} inside the repository checkout: {exc}")
    else:
        body_text = body or ""
    try:
        _facade._require_clean_str(body_text, "body_file content" if body_file is not None else "body")
    except ValueError as exc:
        return "", finish("refused", "invalid_input", str(exc))
    return body_text, None


def _publish_barrier_refusal(finish: _Finish, title: str, body_text: str) -> Optional[dict[str, Any]]:
    """Refuse a PR title or body that references Holdouts before anything is pushed or created."""
    if contains_holdout_reference(title) or contains_holdout_reference(body_text):
        return finish("refused", "information_barrier",
                      "PR title or body references hidden verification scenarios (Information Barrier); refusing to "
                      "publish")
    return None


def local_verification_refusal(
    full_repo: str, branch: str, sha: str, target_base: Optional[str], workstream: Optional[str],
) -> tuple[Optional[str], dict[str, Any]]:
    """``(why the exact (repo, branch, head_sha) is not locally verified against target_base or None, status)``."""
    status = local_branch_verification_status(
        resolve_kanban_db_path(), repo=full_repo, branch=branch, head_sha=sha, workstream=workstream,
    )
    if status.get("verified") is not True:
        return f"Not locally verified at {sha}: {status.get('reason')}", status
    if target_base != status.get("base_branch"):
        return f"base_branch {target_base!r} differs from the verified base {status.get('base_branch')!r}", status
    return None, status


def _local_failing_outcome(refusal: str, status: Mapping[str, Any], tasks: Sequence[Mapping[str, Any]],
                           mechanical_checks_pass: Callable[[set[str]], bool]) -> VerifyOutcome:
    """The countersignable failing set of a local branch's refused verification: a standard round whose cards are all
    ``done`` passes or ``reject`` / ``inconclusive`` (the ``blockers``) with a Code Check and either a Behavior Check
    card or passing Mechanical Checks standing in for it (``mechanical_checks_pass`` over the Code Check card ids), or
    a panel whose rostered consensus is ``reject`` / ``inconclusive`` with every lane done; anything else carries none."""
    lanes = [lane for lane in status.get("lanes") or [] if isinstance(lane, Mapping)]
    by_id = {str(t.get("id")): t for t in tasks}
    if status.get("consensus") not in COUNTERSIGN_VERDICTS or not lanes or any(
            lane.get("status") != "done" for lane in lanes):
        return VerifyOutcome(refusal)
    if status.get("mode") == "panel":
        return _local_panel_outcome(refusal, status, lanes, by_id)
    standard = [lane for lane in lanes if not lane.get("panel_id")]
    buckets = {str(lane["task_id"]): verdict_bucket(lane.get("verdict")) for lane in standard}
    code_ids = {str(lane["task_id"]) for lane in standard if lane.get("phase") == "verify-code"}
    behavior = any(lane.get("phase") == "verify-behavior" for lane in standard)
    if not code_ids or any(b not in ("pass", *COUNTERSIGN_VERDICTS) for b in buckets.values()) \
            or not (behavior or mechanical_checks_pass(code_ids)):
        return VerifyOutcome(refusal)
    failing = {card: str(b) for card, b in buckets.items() if b in COUNTERSIGN_VERDICTS}
    return VerifyOutcome(refusal, verdicts=failing, workstreams=_card_workstreams(by_id, list(failing)))


def _local_panel_outcome(refusal: str, status: Mapping[str, Any], lanes: list[Mapping[str, Any]],
                         by_id: Mapping[str, Mapping[str, Any]]) -> VerifyOutcome:
    panel_id = str(status.get("panel_id") or "")
    members = [str(lane["task_id"]) for lane in lanes if panel_id and lane.get("panel_id") == panel_id]
    workstreams = _card_workstreams(by_id, members)
    roster = expected_panel_lane_ids(panel_id, [{"workstream": ws} for ws in workstreams]) if members else None
    if roster is None or not set(roster) <= set(members):
        return VerifyOutcome(refusal)  # an unknown roster or a missing lane never proves the consensus
    return VerifyOutcome(refusal, panel_id=panel_id, panel_consensus=str(status["consensus"]), workstreams=workstreams)


def _card_workstreams(by_id: Mapping[str, Mapping[str, Any]], card_ids: Sequence[str]) -> tuple[str, ...]:
    return tuple(sorted({task_workstream(by_id[c]) for c in card_ids if c in by_id} - {""}))


def _first_id(evidence: Mapping[str, Any], keys: Sequence[str]) -> Optional[str]:
    return next((str(evidence[k]) for k in keys if evidence.get(k) is not None), None)


def _local_mechanical_checks_pass(code_ids: set[str], *, branch: str, base_branch: Optional[str], sha: str,
                                 workstream: Optional[str]) -> bool:
    """Whether passing zero-LLM Mechanical Checks stand in for the Behavior Check of a local round
    (``blackbox_mode: mechanical_only``), by the rule `local_branch_verification_status` applies: the newest
    unsuperseded ``mechanical_only`` ``spawn_verify`` row naming one of ``code_ids`` names no Behavior Check card,
    targets exactly (``branch``, ``base_branch``, ``sha``) and carries a `valid_mechanical_checks_receipt`. An
    unreadable `trail.db` or no such row is ``False`` (fail closed)."""
    rows = query_decisions_by_name_safe("spawn_verify", workstream=workstream or None, phase="verify",
                                        include_superseded=False)
    for row in rows or []:
        raw = row.get("evidence")
        ev: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        if ev.get("blackbox_mode") in BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY and _first_id(ev, _LANE_KEYS["code"]) in code_ids:
            return ((ev.get("branch"), ev.get("base_branch"), ev.get("head_sha")) == (branch, base_branch, sha)
                    and _replaces_behavior_check(ev))
    return False


def local_verify_outcome(
    full_repo: str, branch: str, sha: str, target_base: Optional[str], workstream: Optional[str],
) -> VerifyOutcome:
    """`local_verification_refusal` as a `VerifyOutcome` (round head ``sha``) with its countersignable failing set,
    held by a failing latest exact-target Mechanical Verification receipt."""
    refusal, status = local_verification_refusal(full_repo, branch, sha, target_base, workstream)
    if refusal is None:
        return VerifyOutcome(None)
    if target_base != status.get("base_branch"):
        return VerifyOutcome(refusal)
    _, tasks, runs = query_local_verify_cards(resolve_kanban_db_path(), branch=branch, workstream=workstream)

    def mechanical(code_ids: set[str]) -> bool:
        return _local_mechanical_checks_pass(code_ids, branch=branch, base_branch=target_base, sha=sha,
                                            workstream=workstream)

    outcome = replace(_local_failing_outcome(refusal, status, tasks, mechanical), round_head_sha=sha)
    lane_ids = {str(lane.get("task_id")) for lane in status.get("lanes") or [] if isinstance(lane, Mapping)}
    refs = _receipt_refs(_local_round_evidence(lane_ids, branch=branch, workstream=workstream),
                         [runs.get(card, []) for card in sorted(lane_ids)])
    return _mechanical_verify_hold(outcome, full_repo, branch, live_head=sha, base_branch=target_base, refs=refs,
                                   workstreams=(workstream or "", *outcome.workstreams))


def _local_round_evidence(lane_ids: set[str], *, branch: str, workstream: Optional[str]) -> Mapping[str, Any]:
    """Evidence of the newest unsuperseded ``spawn_verify`` row of ``branch`` naming one of ``lane_ids`` (``{}``
    when there is none; an unreadable `trail.db` is caught by `_receipt_integrity`)."""
    rows = query_decisions_by_name_safe("spawn_verify", workstream=workstream or None, phase="verify",
                                        include_superseded=False)
    for row in rows or []:
        ev = row.get("evidence")
        if isinstance(ev, Mapping) and ev.get("branch") == branch and _round_card_ids(ev) & lane_ids:
            return ev
    return {}


def _publish_verification_refusal(
    finish: _Finish, result: dict[str, Any], *, full_repo: str, branch: str, sha: str, target_base: str,
    workstream: Optional[str],
) -> Optional[dict[str, Any]]:
    """Refuse unless the exact ``(repo, branch, head_sha)`` passed local verification against ``target_base``."""
    refusal, status = local_verification_refusal(full_repo, branch, sha, target_base, workstream)
    result["verification"] = {k: status.get(k) for k in ("verified", "mode", "consensus", "reason", "panel_id",
                                                          "base_branch")}
    return None if refusal is None else finish("refused", "local_verification", refusal)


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
    result["change_id"] = number if number and number > 0 else None
    result["url"] = str(live.get("url") or "") or None
    result["state"] = live.get("state")
    result["draft"] = bool(live.get("isDraft"))
    live_head = str(live.get("headRefOid") or "").lower()
    live_base = str(live.get("baseRefName") or "")
    return live_head, live_base


def _publish_finisher(
    result: dict[str, Any], slug: list[str], *,
    workstream: Optional[str], card_id: Optional[str], actor: Optional[str],
) -> _Finish:
    """Build the trail-recording ``finish``; ``slug[0]`` is read at call time so later re-resolution applies."""
    def finish(outcome: str, reason: str, error: Optional[str] = None) -> dict[str, Any]:
        if error:
            result["error"] = error
        result["refused"] = outcome == "refused"
        if outcome == "refused":
            result["check"] = reason
        _record_publish(result, outcome=outcome, reason=reason, repo_slug=slug[0],
                        workstream=workstream, card_id=card_id, actor=actor)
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
    try:
        validate_repo_path(full_repo)
    except ValueError:
        return None, None, "", finish(
            "refused", "unregistered_repo", f"Registered entry for {spec!r} has no valid owner/repo"
        )
    result["repo"] = full_repo
    if is_local_only_repo(entry):
        return None, None, "", finish("refused", "local_only", local_only_error(entry, "publish (git push + PR)"))
    try:
        repo_forge_id(entry)
        repo_host(entry)
    except ValueError as exc:
        return None, None, "", finish("refused", "invalid_input", str(exc))
    if cwd is None:
        return None, None, "", finish(
            "refused", "missing_checkout", f"Local checkout for {full_repo} is not registered or missing"
        )
    return entry, cwd, full_repo, None


def _create_via_forge(
    finish: _Finish, result: dict[str, Any], body_text: str, entry: dict[str, Any], *, target_base: str,
    clean_branch: str, clean_title: str, draft: bool, sha: str,
) -> dict[str, Any]:
    """Open the Change through the entry's Forge Adapter (GitLab: ``glab mr create`` + API readback of the exact
    head SHA and target branch)."""
    try:
        summary = repo_forge(entry).create_change(CreateChangeReq(
            repo=repo_identity(entry), head_branch=clean_branch, base_branch=target_base, head_sha=sha,
            title=clean_title, body=body_text, draft=draft, checkout=entry_checkout(entry),
        ))
    except ChangeCreatedError as exc:
        result.update(created=True, url=exc.url)
        return finish("error", "readback_failed", f"change created, but its readback failed: {exc}")
    except FORGE_ERRORS as exc:
        return finish("error", "create_failed", f"change creation failed: {exc}")
    result.update(created=True, change_id=summary.change_id, url=summary.url, draft=summary.draft, state="OPEN")
    if summary.head_sha != sha or summary.base_branch != target_base:
        return finish("error", "readback_mismatch",
                      f"live change does not match the verified publish (head {summary.head_sha or '?'} vs {sha}, "
                      f"base {summary.base_branch or '?'} vs {target_base})")
    result.update(head_sha=summary.head_sha, ok=True, published=True)
    return finish("published", "published")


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
    if result["change_id"] is None or live_head != sha or live_base != target_base:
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
    workstream: Optional[str] = None,
    card_id: Optional[str] = None,
    actor: Optional[str] = "orchestrator",
) -> dict[str, Any]:
    """Push a verified local branch by exact SHA and open its GitHub PR (explicit publish step).

    Every precondition is checked before any remote call: valid inputs, a registered repo with a
    local checkout, ``branch`` distinct from the target base, and ``refs/heads/<branch>`` resolving
    to exactly ``expected_head_sha``, which must have passed local verification
    (`verification.local_branch_verification_status`) against the target base (``check: local_verification``),
    and a title / body free of Holdout references (``information_barrier``). ``body_file`` (CLI only) is a
    relative, non-hidden, regular non-symlink file inside the registered checkout. Any failure returns
    ``ok: False`` with ``refused: True`` and nothing pushed. The push sends
    ``<expected_head_sha>:refs/heads/<branch>`` (never the moving branch name), the body travels via a temporary ``--body-file`` that is always removed, and
    success is reported only after ``gh pr view`` confirms the live PR head and base. Each call
    appends a ``publish_change`` row (``phase="publish"``) to ``trail.db``.
    """
    result: dict[str, Any] = {
        "ok": False,
        "published": False,
        "pushed": False,
        "created": False,
        "refused": False,
        "repo": None,
        "change_id": None,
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
    finish = _publish_finisher(result, slug, workstream=workstream, card_id=card_id, actor=actor)

    try:
        spec, clean_branch, clean_remote, sha, clean_title, clean_base = _publish_preflight(
            result, repo_spec, branch, expected_head_sha=expected_head_sha, title=title, body=body,
            body_file=body_file, base_branch=base_branch, draft=draft, remote=remote,
            workstream=workstream, card_id=card_id, actor=actor,
        )
    except ValueError as exc:
        return finish("refused", "invalid_input", str(exc))

    entry, cwd, full_repo, stop = _resolve_publish_checkout(finish, result, spec, slug)
    if stop is not None or cwd is None:
        return stop or result
    body_text, stop = _publish_body_text(finish, body, body_file, cwd)
    if stop is not None:
        return stop
    stop = _publish_barrier_refusal(finish, clean_title, body_text)
    if stop is not None:
        return stop
    target_base, stop = _publish_target_base(finish, result, entry, cwd, clean_branch, clean_base)
    if stop is not None:
        return stop
    stop = _publish_check_local(finish, result, cwd, clean_branch, clean_remote, sha)
    if stop is not None:
        return stop
    stop = _publish_verification_refusal(finish, result, full_repo=full_repo, branch=clean_branch, sha=sha,
                                         target_base=target_base, workstream=workstream)
    if stop is not None:
        return stop

    stop = _publish_push(finish, cwd, clean_remote, sha, clean_branch)
    if stop is not None:
        return stop
    result["pushed"] = True

    if not is_github(entry):
        return _create_via_forge(finish, result, body_text, entry, target_base=target_base, clean_branch=clean_branch,
                                 clean_title=clean_title, draft=draft, sha=sha)
    return _create_and_verify_pr(
        finish, result, body_text, full_repo=full_repo, target_base=target_base, clean_branch=clean_branch,
        clean_title=clean_title, draft=draft, sha=sha, host=repo_host(entry),
    )

# --- forge-neutral Change gate / land (``change_gate`` / ``land_change``) -----------------------------------
# A ``github`` repository keeps the full ``gh`` GraphQL Merge Gate and ``gh pr merge --match-head-commit`` path; a
# ``gitlab`` merge request or a ``local`` branch Change is gated and landed through its `ports.ForgeAdapter`, with the
# same fail-closed policy: exact verified head, a clean Merge Gate, passing Verify state at that SHA, and one durable
# ``land_change`` row whatever the outcome.


def inspect_change_gate(
    repo_spec: str,
    change_id: Any,
    *,
    verified_head_sha: Optional[str] = None,
    fetch: bool = False,
    record_trail: bool = True,
    workstream: Optional[str] = None,
    card_id: Optional[str] = None,
    actor: str = "orchestrator",
) -> dict[str, Any]:
    """The Merge Gate of one Change: a PR / MR number, or (``local`` forge) a branch name gated against the
    registered default branch. Invalid ids raise ``ValueError`` before any forge call; with ``record_trail`` one
    ``change_gate`` row is appended."""
    entry = get_repo(repo_spec)
    forge = repo_forge_id(entry)
    cid = validate_change_id(change_id, forge=forge)
    if forge != "local":
        return inspect_pr_gate(repo_spec, int(cid), verified_head_sha=verified_head_sha, fetch=fetch,
                               record_trail=record_trail, workstream=workstream, card_id=card_id, actor=actor)
    assert entry is not None  # a `local` forge id only resolves from a registered entry
    gate = inspect_forge_gate(repo_spec, entry, cid, verified_head_sha=verified_head_sha, check_trunk_drift=False,
                               fetch=False, remote="origin", merge_pinned=bool(verified_head_sha))
    if record_trail:
        record_change_gate(repo_spec, cid, gate, workstream=workstream, card_id=card_id, actor=actor)
    return gate


def _refusal(res: dict[str, Any], error: str, *, refused: bool = True) -> dict[str, Any]:
    res.update(ok=False, merged=False, queued=False, refused=refused, error=error)
    return res


def _local_gate(full_repo: str, branch: str, sha: str, base: Optional[str],
                workstream: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """``(countersign id, refusal)`` of a local branch's verification at exactly ``sha`` against ``base``."""
    outcome = local_verify_outcome(full_repo, branch, sha, base, workstream)
    if outcome.refusal is None:
        return None, None
    bind = _head_binding(sha, allow_patch_continuity=False, cwd=None, base_branch=base)
    accepted = countersign_acceptance(outcome, full_repo=full_repo, change_id=branch, live_head=sha, bind=bind)
    return (accepted, None) if accepted else (None, _held_refusal(outcome))


def _verification_refusal(
    res: dict[str, Any], entry: dict[str, Any], gate: dict[str, Any], sha: str, workstream: Optional[str],
) -> Optional[str]:
    """Why the Verify state at exactly ``sha`` forbids landing: a local branch needs passing local verification
    against its base; a merge request needs the same Verify / Panel state as a GitHub PR. A rejected / inconclusive
    failing set covered by an owner countersign is accepted and marks ``res`` ``countersigned``."""
    full_repo, base = str(entry["repo"]), gate.get("base_branch")
    if gate.get("forge") == "local":
        accepted, refusal = _local_gate(full_repo, str(gate["change_id"]), sha, base, workstream)
    else:
        accepted, refusal = _verify_gate(full_repo, int(gate["change_id"]), live_head=sha, allow_patch_continuity=False,
                                         cwd=entry_checkout(entry), base_branch=base)
    if accepted:
        res.update(countersigned=True, countersign_decision_id=accepted)
    return refusal


def _bind_local_workstream(res: dict[str, Any], entry: dict[str, Any], gate: dict[str, Any], sha: str) -> Optional[str]:
    """Bind an omitted ``workstream`` on a local landing to the one Workstream whose Verify cards pass at the exact
    ``(repo, branch, head_sha)`` and base, so its ``land_change`` row settles that delivery unit. Refuses (before any
    Git update) when several Workstreams verify it, or when cards exist but no single Workstream verifies it."""
    if gate.get("forge") != "local" or res.get("workstream"):
        return None
    full_repo, branch, base = str(entry["repo"]), str(gate["change_id"]), gate.get("base_branch")
    _, tasks, _ = query_local_verify_cards(resolve_kanban_db_path(), branch=branch)
    candidates = sorted({task_workstream(t) for t in tasks} - {""})
    verified = [ws for ws in candidates if _local_gate(full_repo, branch, sha, base, ws)[1] is None]
    if len(verified) > 1:
        return (f"{branch!r} at {sha} is verified in several workstreams ({', '.join(verified)}); "
                "pass workstream explicitly to choose the delivery unit this landing settles")
    if verified:
        res["workstream"] = verified[0]
        return None
    if candidates:
        return _local_gate(full_repo, branch, sha, base, None)[1] or (
            f"{branch!r} at {sha} is not verified within any single workstream; pass workstream explicitly")
    return None


def _base_refusal(gate: dict[str, Any], expected_base_branch: Optional[str]) -> Optional[str]:
    if expected_base_branch is None or gate.get("base_branch") == expected_base_branch:
        return None
    return (f"Destination mismatch: landing was approved onto {expected_base_branch!r}, but the change now lands onto "
            f"{gate.get('base_branch')!r}; request a new approval")


def _gate_refusal(gate: dict[str, Any], sha: str, allow_stacked_merge: bool) -> Optional[str]:
    if not gate.get("ok"):
        return str(gate.get("error") or "Merge Gate inspection failed")
    if gate.get("head_sha") != sha:
        return f"HEAD mismatch: expected {sha}, live change is at {gate.get('head_sha')}"
    if gate.get("is_stacked") and not allow_stacked_merge:
        return (f"Change {gate['change_id']} is stacked on {gate.get('base_branch')!r} (default branch "
                f"{gate.get('default_branch')!r}); land the stack bottom-up, or pass allow_stacked_merge=True")
    if not gate.get("ready_to_merge"):
        return "Change failed the Merge Gate: " + "; ".join(gate.get("blockers") or [])
    return None


def _land_with_adapter(
    res: dict[str, Any], entry: dict[str, Any], cid: Any, sha: str, method: str, base_branch: Any,
    delete_branch: bool, local: bool,
) -> bool:
    """Land through the forge adapter into ``res``; ``False`` when the adapter raised (``res`` is then a refusal).
    A local landing commits under the Build card's pr_title and defers branch deletion to `release_local_branch`."""
    title = query_local_build_title(resolve_kanban_db_path(), repo=str(entry["repo"]), branch=str(cid)) if local else None
    try:
        landed = repo_forge(entry).land_change(LandReq(
            repo=repo_identity(entry), change_id=cid, expected_head_sha=sha, method=method,
            base_branch=base_branch, delete_branch=delete_branch and not local,
            commit_title=title, checkout=entry_checkout(entry),
        ))
    except FORGE_ERRORS as exc:
        _refusal(res, f"land failed: {exc}", refused=False)
        return False
    res.update(ok=landed.ok, merged=landed.merged, queued=landed.state == "QUEUED", refused=landed.refused,
               landed_sha=landed.landed_sha, url=landed.url or res["url"], error=landed.error)
    return True


def _land_via_forge(
    repo_spec: str, entry: dict[str, Any], cid: Any, res: dict[str, Any], *, expected_head_sha: Any,
    method: Any, delete_branch: bool, allow_stacked_merge: bool, check_trunk_drift: bool, fetch: bool,
    expected_base_branch: Optional[str],
) -> dict[str, Any]:
    forge = res["forge"]
    try:
        if expected_head_sha is None:
            raise ValueError(f"expected_head_sha is required to land a {forge} change (exact verified HEAD)")
        sha = validate_full_sha(expected_head_sha)
        if expected_base_branch is not None:
            validate_default_branch(expected_base_branch)
        resolved = resolve_land_method(forge=forge, repo_slug=str(entry["slug"]), override=method)
    except ValueError as exc:
        return _refusal(res, str(exc))
    res.update(expected_head_sha=sha, method=resolved)
    gate = inspect_forge_gate(repo_spec, entry, cid, verified_head_sha=sha, check_trunk_drift=check_trunk_drift, fetch=fetch,
                               remote="origin", merge_pinned=True, source="land_change")
    res.update(gate=gate, head_sha=gate.get("head_sha"), url=gate.get("url"), base_branch=gate.get("base_branch"))
    local = forge == "local"
    if local and str(cid) == gate.get("base_branch"):  # before the MERGED shortcut, which would skip this refusal
        return _refusal(res, f"cannot land {cid!r} onto itself")
    # A verified local branch still at ``sha`` but already merged into its base is a landing interrupted before its
    # branch was released: it skips the Merge Gate (nothing is merged again) and only finishes the release.
    landed_before = local and delete_branch and gate.get("ok") and gate.get("state") == "MERGED" \
        and gate.get("head_sha") == sha
    refusal = _base_refusal(gate, expected_base_branch) or \
        (None if landed_before else _gate_refusal(gate, sha, allow_stacked_merge)) or \
        _bind_local_workstream(res, entry, gate, sha) or _verification_refusal(res, entry, gate, sha, res["workstream"])
    if refusal is not None:
        return _refusal(res, refusal)
    if landed_before:
        res.update(ok=True, merged=True, refused=False)
    elif not _land_with_adapter(res, entry, cid, sha, resolved, gate.get("base_branch"), delete_branch, local):
        return res
    warning, notes = release_local_branch(entry, str(cid), sha, base_branch=gate.get("base_branch"),
                                          landed_sha=res["landed_sha"]) \
        if local and res["merged"] and delete_branch else (None, [])
    if notes:
        res["release_notes"] = notes
    if warning:
        res["error"] = f"{res['error']}; {warning}" if res["error"] else f"landed, but {warning}"
    return res


def land_change(
    repo_spec: str,
    change_id: Any,
    *,
    expected_head_sha: Optional[str] = None,
    method: Optional[str] = None,
    delete_branch: bool = True,
    workstream: Optional[str] = None,
    allow_patch_continuity: bool = False,
    allow_stacked_merge: bool = False,
    check_trunk_drift: bool = True,
    fetch: bool = False,
    record_trail: bool = True,
    card_id: Optional[str] = None,
    actor: str = "orchestrator",
    expected_base_branch: Optional[str] = None,
) -> dict[str, Any]:
    """Land one verified Change at its exact HEAD on the repository's forge and record one ``land_change`` row.

    ``github``: `merge_pr` (unchanged ``gh`` gate, ``--match-head-commit``, patch-continuity option). ``gitlab`` /
    ``local``: ``expected_head_sha`` is required and must equal the live head (no patch-continuity rebase
    allowance); the forge Merge Gate must be clean, the Verify state at that SHA must pass (local verification for
    a local branch), and the adapter lands it by ``method`` (`config.resolve_land_method`: a local branch can also
    ``fast-forward``) onto its base; a local landing without ``workstream`` binds the one verified Workstream. The trail
    row keeps ``change_id``, ``head_sha``, ``landed_sha``, ``method``, ``delete_branch`` and ``merged`` even when
    the branch is kept. An invalid ``change_id`` raises ``ValueError`` before any forge call or row.
    ``expected_base_branch`` (GitLab / local only) refuses landing onto any other destination. A local branch is
    refused before any Git update while ``trail.db`` is unwritable, and a landing whose row then fails to record
    returns ``merged`` with ``ok: False`` and ``trail_recorded: False`` (settlement pending, never re-land)."""
    entry = get_repo(repo_spec)
    forge = repo_forge_id(entry)
    cid = validate_change_id(change_id, forge=forge)
    if forge == "github":
        if expected_base_branch is not None:
            raise ValueError("expected_base_branch is not supported on the github forge")
        return {**merge_pr(
            repo_spec, int(cid), expected_head_sha=expected_head_sha, method=method,
            delete_branch=delete_branch, workstream=workstream, allow_patch_continuity=allow_patch_continuity,
            allow_stacked_merge=allow_stacked_merge, check_trunk_drift=check_trunk_drift, fetch=fetch,
            record_trail=record_trail, card_id=card_id, actor=actor,
        ), "change_id": int(cid)}
    assert entry is not None  # a non-github forge id only resolves from a registered entry
    res: dict[str, Any] = {
        "ok": False, "merged": False, "queued": False, "refused": True, "forge": forge, "repo": entry.get("repo"),
        "change_id": cid, "head_sha": None, "landed_sha": None,
        "method": None, "delete_branch": bool(delete_branch), "url": None, "error": None, "workstream": workstream,
    }
    if allow_patch_continuity:
        _refusal(res, f"allow_patch_continuity is not supported on the {forge} forge; re-verify the live head")
    elif forge == "local" and record_trail and not trail_writable():
        # A local landing settles only through its land_change row, so never move the base unrecordably.
        _refusal(res, "trail.db is not writable; refusing to land a local branch whose landing cannot be recorded")
    else:
        _land_via_forge(repo_spec, entry, cid, res, expected_head_sha=expected_head_sha, method=method,
                        delete_branch=bool(delete_branch), allow_stacked_merge=allow_stacked_merge,
                        check_trunk_drift=bool(check_trunk_drift), fetch=bool(fetch),
                        expected_base_branch=expected_base_branch)
    if record_trail:
        recorded = record_land(repo_spec, cid, res, expected_head_sha=res.get("expected_head_sha"),
                               method=res.get("method"), delete_branch=bool(delete_branch),
                               allow_patch_continuity=bool(allow_patch_continuity),
                               allow_stacked_merge=bool(allow_stacked_merge),
                               workstream=res["workstream"], card_id=card_id, actor=actor,
                               countersign_decision_id=res.get("countersign_decision_id"))
        if forge == "local":
            _settle_local_record(res, recorded is not None)
    return res


def _settle_local_record(res: dict[str, Any], recorded: bool) -> None:
    """A landed local branch whose ``land_change`` row was not recorded stays ``merged`` but not ``ok``: its
    workstream cannot settle until the row exists, and landing it again must never be the remedy."""
    res["trail_recorded"] = recorded
    if res.get("merged") and not recorded:
        res.update(ok=False, error="local git update succeeded, but its land_change trail row could not be "
                                   "recorded: settlement is pending; do not land it again")
