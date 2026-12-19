"""Settle absorbed stacked Changes at the parent's landing (#620): a tracked direct child that the forge merged into the
parent's head branch is delivered by the parent's verified landing on the default branch, so it gets one reserved
merged ``land_change`` row attributed to that landing (``absorbed: true``).

Thin shell over the pure `repos.absorption` decision: it reads the board and the Decision Trail (the tracked Changes,
a locator only), the forge (each candidate's merge record) and Git (commit ancestry), then appends in one serialized
Trail transaction. Runs only after the parent's merged row is durable; any lookup or write failure leaves that child
unsettled and never touches the parent's landing. No read path settles anything.
"""

from __future__ import annotations

import logging
import sqlite3
import sys
from typing import Any, Mapping, Optional

from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN, load_runs_by_task, open_board_ro, task_workstream
from ..foundation.vocabulary import WORKER_PROFILE, StateUnknown
from ..metrics.build_progress import card_stamps
from ..trail import log_decision_once, published_changes_from_trail
from ..trail.countersign import merged_landing
from ..verification.panel import card_targets, parse_json_dict
from ..verification.pause import build_handoff, build_target, card_phase
from .absorption import ChangeMerge, ParentLanding, absorption_refusal, child_refusal, parent_refusal
from .forge import FORGE_ERRORS, entry_checkout, fetch_change_head, repo_forge, repo_forge_id, repo_identity
from .git_ops import verify_commit

_facade = sys.modules[__package__]
logger = logging.getLogger(__name__)
_REMOTE_FORGES = ("github", "gitlab")


class ParentNotActive(RuntimeError):
    """The parent's merged ``land_change`` row is no longer its active landing: nothing is appended."""


_CHILD_ERRORS: tuple[type[BaseException], ...] = (*FORGE_ERRORS, sqlite3.Error, ParentNotActive)


def _number(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _build_change(task: Mapping[str, Any], runs: list[dict[str, Any]]) -> Optional[tuple[str, int, str]]:
    """``(repo, Change number, base branch)`` a Build Card recorded (handoff first, then its trusted header)."""
    handoff = build_handoff([parse_json_dict(r.get("metadata")) for r in runs])
    try:
        pr, local = card_targets(dict(task), runs)
        target = build_target(pr, local, handoff)
    except (TypeError, ValueError):
        return None
    stamped_repo, stamped_base = card_stamps(task.get("body"))
    repo = target["repo"] or handoff.get("repo") or stamped_repo
    number = _number(target["pr_number"]) or _number(handoff.get("pr_number"))
    base = handoff.get("base_branch") or stamped_base
    if not isinstance(repo, str) or number is None or not isinstance(base, str):
        return None
    return repo, number, base


def _board_builds() -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    with open_board_ro() as conn:
        rows = conn.execute(f"SELECT * FROM tasks WHERE assignee = ? AND COALESCE({KANBAN_WORKSTREAM_COLUMN}, '') "
                            "!= '' ORDER BY created_at ASC, rowid ASC", (WORKER_PROFILE,)).fetchall()
        builds = [dict(r) for r in rows if card_phase(dict(r)) == "build"]
        return builds, load_runs_by_task(conn, [b["id"] for b in builds]) if builds else {}


def tracked_children(full_repo: str, parent_change: int, head_branch: str) -> dict[int, tuple[str, str]]:
    """``{Change number: (Workstream, newest Build Card id or "")}`` of every tracked Change of ``full_repo`` recorded
    against ``head_branch`` by a Build Card handoff / header or a ``publish_change`` row; a Change tracked by several
    Workstreams is dropped (ambiguous). Locators only: the forge proves the merge."""
    builds, runs = _board_builds()
    found: dict[int, dict[str, str]] = {}
    for build in builds:
        change = _build_change(build, list(runs.get(build["id"]) or []))
        if change is not None and change[0].lower() == full_repo.lower() and change[2] == head_branch:
            found.setdefault(change[1], {})[task_workstream(build)] = str(build["id"])
    published = published_changes_from_trail({task_workstream(b) for b in builds})
    for workstream, entries in published.items():
        for e in entries:
            if e["repo"].lower() == full_repo.lower() and e["base_branch"] == head_branch:
                found.setdefault(e["change_id"], {}).setdefault(workstream, "")
    return {n: next(iter(by_ws.items())) for n, by_ws in found.items() if len(by_ws) == 1 and n != parent_change}


def merge_in_head(entry: Mapping[str, Any], parent_change: int, merge_sha: str, head_sha: str) -> Optional[bool]:
    """Whether ``merge_sha`` equals or is an ancestor of ``head_sha`` in the registered checkout (replacement refs
    disabled; the parent head is fetched through its forge refspec when missing); ``None`` when unknown."""
    cwd = entry_checkout(entry)
    if cwd is None:
        return None
    if verify_commit(cwd, head_sha) != head_sha:
        fetch_change_head(cwd, "origin", entry, parent_change)
    if verify_commit(cwd, head_sha) != head_sha or verify_commit(cwd, merge_sha) != merge_sha:
        return None
    proc = _facade._run_git_ro(["--no-replace-objects", "merge-base", "--is-ancestor", merge_sha, head_sha], cwd=cwd)
    return {0: True, 1: False}.get(proc.returncode)


def _evidence(full_repo: str, parent_row: Mapping[str, Any], parent: ParentLanding, landed_sha: Any,
              merge: ChangeMerge) -> dict[str, Any]:
    """The child's merged ``land_change`` evidence: its own repo / number / URL / head; ``landed_sha`` is the trunk
    commit of the parent landing that delivered it, ``child_merge_sha`` its own merge into the stack. No child
    method, Verify, review, countersign or branch deletion is claimed."""
    return {
        "change_id": merge.change_id, "repo": full_repo, "head_sha": merge.head_sha or None,
        "expected_head_sha": None, "landed_sha": landed_sha, "method": None, "delete_branch": False, "merged": True,
        "url": merge.url, "absorbed": True, "parent_land_decision_id": parent_row["id"],
        "parent_change_id": parent.change_id, "parent_head_sha": parent.head_sha, "child_merge_sha": merge.merge_sha,
        "target_branch": parent.head_branch, "child_merged_at": merge.merged_at, "parent_merged_at": parent.merged_at,
    }


def record_absorbed(repo_spec: str, full_repo: str, parent_row: Mapping[str, Any], parent: ParentLanding,
                    landed_sha: Any, merge: ChangeMerge, *, workstream: str, card_id: str, actor: str
                    ) -> tuple[dict[str, Any], str]:
    """``(row, status)`` of the child's one merged ``land_change`` row: in a single Trail write transaction the
    parent's row must still be its active merged landing (else `ParentNotActive`, nothing written) and an existing
    merged landing of the child (direct or absorbed) is returned instead of appending (``"existing"``)."""
    def existing(conn: sqlite3.Connection) -> Optional[str]:
        if (merged_landing(conn, full_repo, parent.change_id) or {}).get("id") != parent_row["id"]:
            raise ParentNotActive(f"Change #{parent.change_id}'s landing {parent_row['id']} is not active")
        return (merged_landing(conn, full_repo, merge.change_id) or {}).get("id")

    return log_decision_once(
        "land_change", existing=existing, repo_slug=str(repo_spec or ""), phase="merge",
        why=f"Change #{merge.change_id} absorbed: merged into {parent.head_branch!r}, delivered by Change "
            f"#{parent.change_id}'s landing",
        evidence=_evidence(full_repo, parent_row, parent, landed_sha, merge), result="merged",
        workstream=workstream, card_id=card_id, actor=actor or "orchestrator",
    )


def parent_landing(change_id: Any, res: Mapping[str, Any]) -> ParentLanding:
    return ParentLanding(
        change_id=change_id, head_branch=res.get("head_branch"), head_sha=res.get("head_sha"),
        base_branch=res.get("base_branch"), default_branch=res.get("default_branch"), merged_at=res.get("merged_at"),
        verified_head_sha=res.get("verified_head_sha"),
    )


def _settle_one(entry: Mapping[str, Any], repo_spec: str, parent_row: Mapping[str, Any], parent: ParentLanding,
                res: Mapping[str, Any], number: int, tracked: tuple[str, str], actor: str) -> Optional[dict[str, Any]]:
    full_repo = str(entry["repo"])
    merge = repo_forge(entry).inspect_merge(repo_identity(entry), number)
    if child_refusal(parent, merge) is not None:
        return None
    ancestry = merge_in_head(entry, int(parent.change_id), str(merge.merge_sha), str(parent.head_sha))
    if absorption_refusal(parent, merge, ancestry) is not None:
        return None
    row, status = record_absorbed(repo_spec, full_repo, parent_row, parent, res.get("landed_sha"), merge,
                                  workstream=tracked[0], card_id=tracked[1], actor=actor)
    return {"change_id": number, "decision_id": row.get("id"), "status": status}


def settle_absorbed_children(entry: Optional[Mapping[str, Any]], repo_spec: str, change_id: Any, res: dict[str, Any],
                             parent_row: Optional[Mapping[str, Any]], *, actor: str) -> None:
    """After ``change_id``'s (of the registered ``entry``) merged ``land_change`` row (``parent_row``) is durable: settle each tracked direct child
    the forge merged into its head branch and whose merge commit is in the exact verified head it landed
    (`absorption.absorption_refusal`); ``res["absorbed_changes"]`` lists them. Every failure is logged and leaves that
    child unsettled; the parent's landing and ``res`` status never change."""
    if not res.get("merged") or not isinstance(parent_row, Mapping) or parent_row.get("result") != "merged":
        return
    parent = parent_landing(change_id, res)
    if entry is None or repo_forge_id(entry) not in _REMOTE_FORGES or parent_refusal(parent) is not None:
        return
    try:
        children = tracked_children(str(entry["repo"]), int(change_id), str(parent.head_branch))
    except (StateUnknown, sqlite3.Error, OSError) as exc:
        logger.warning("factonio: absorbed-stack lookup for #%s skipped: %s", change_id, exc)
        return
    settled = []
    for number, tracked in sorted(children.items()):
        try:
            outcome = _settle_one(entry, repo_spec, parent_row, parent, res, number, tracked, actor)
        except _CHILD_ERRORS as exc:
            logger.warning("factonio: absorbed Change #%s left unsettled: %s", number, exc)
            continue
        if outcome is not None:
            settled.append(outcome)
    if settled:
        res["absorbed_changes"] = settled
