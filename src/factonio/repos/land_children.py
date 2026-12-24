"""Protect the open Changes stacked on a Change while it lands (#737): thin shell over the pure
`repos.child_protection` decision, using the forge's own open Changes (a child needs no Factonio record).

Runs only around an authorized landing, and edits only after its confirmed merge. No failure here raises, refuses or
undoes the landing: it is logged, and the report says what is not known.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import Any, Mapping, Optional, Union

from ..foundation.ports import ChangeMerge, ChangeSummary
from .absorption import ParentLanding, is_branch
from .child_protection import (
    ChildOutcome,
    ChildProtection,
    awaits_move,
    branch_kept,
    child_outcome,
    direct_children,
    edit_refusal,
    local_report,
    move_refusal,
    remote_report,
    source_refusal,
)
from .forge import entry_checkout, is_github, repo_forge, repo_identity
from .pause_gate import forge_pause_refusal

logger = logging.getLogger(__name__)
_STATE_UNREAD = "its Workstream state could not be read"


@dataclass(frozen=True)
class Inventory:
    """The direct children one forge listing showed; not ``complete`` when it failed or was partial.
    ``source_protected``: whether the forge protects the source branch (``None``: not known)."""
    rows: Mapping[int, ChangeSummary] = field(default_factory=dict)
    complete: bool = False
    source_protected: Optional[bool] = None


def list_children(entry: Mapping[str, Any], parent: ParentLanding) -> Inventory:
    """What `protect_children` needs from before the merge: the children, and whether their base is protected (asked
    while the branch certainly exists: the forge may remove it on merge)."""
    if source_refusal(parent) is not None:
        return Inventory()
    return replace(_listed(entry, parent), source_protected=_source_protected(entry, parent.change_id))


def _source_protected(entry: Mapping[str, Any], change_id: Any) -> Optional[bool]:
    if not is_github(entry):  # no other forge's children are moved
        return None
    try:
        return repo_forge(entry).source_branch_protected(repo_identity(entry), change_id)
    except Exception as exc:  # an unknown protection keeps the children
        logger.warning("factonio: protection of the source branch of #%s not read: %s", change_id, exc)
        return None


def _listed(entry: Mapping[str, Any], parent: ParentLanding) -> Inventory:
    """The open Changes based on ``parent``'s head branch right now (nothing is listed for a fork or unknown head)."""
    if source_refusal(parent) is not None:
        return Inventory()
    try:
        listed = repo_forge(entry).list_open_changes(repo_identity(entry), base_branch=str(parent.head_branch))
        return Inventory(*direct_children(parent, listed))
    except Exception as exc:  # discovery is cleanup, never a gate
        logger.warning("factonio: open children of #%s not listed: %s", parent.change_id, exc)
        return Inventory()


def _read(entry: Mapping[str, Any], number: int) -> Optional[ChangeMerge]:
    try:
        return repo_forge(entry).inspect_merge(repo_identity(entry), number)
    except Exception as exc:  # an unreadable child is reported as unknown
        logger.warning("factonio: child #%s could not be read: %s", number, exc)
        return None


def _pause_reason(entry: Mapping[str, Any], change: Union[int, str]) -> Optional[str]:
    """Why the Workstream recorded for a child's number or head branch forbids editing it (`forge_pause_refusal`),
    else ``None``."""
    try:
        refusal = forge_pause_refusal(None, str(entry["repo"]), change, "retargeting")
    except Exception as exc:  # an unknown pause state protects the child
        logger.warning("factonio: pause state of child %s unknown: %s", change, exc)
        return _STATE_UNREAD
    if refusal is None:
        return None
    if "blocked_by" not in refusal:
        return "its Workstream is paused"
    return "its Workstream delivers through an integration branch" \
        if refusal["blocked_by"] == "integration_unavailable" else _STATE_UNREAD


def _child_pause(entry: Mapping[str, Any], number: int, child: ChangeMerge) -> Optional[str]:
    """`_pause_reason` by number, then by head branch: a Build may have recorded only its branch. A fork's branch is
    another branch than the same-named one of this repository, so only its number counts."""
    by_number = _pause_reason(entry, number)
    if by_number is not None or child.is_cross_repository is True:
        return by_number
    return _pause_reason(entry, child.head_branch) if is_branch(child.head_branch) else _STATE_UNREAD


def _protect_one(entry: Mapping[str, Any], parent: ParentLanding, number: int) -> ChildOutcome:
    """Move one child to the parent's destination, judged on its live state right before and after the edit."""
    child = _read(entry, number)
    if child is None:
        return branch_kept(number, "its live state could not be read, so it was not moved")
    refusal = _child_pause(entry, number, child) or move_refusal(parent, child)
    if refusal is not None or not awaits_move(parent, child):
        return child_outcome(parent, child, refusal or "")
    try:
        repo_forge(entry).retarget_change(repo_identity(entry), number, str(parent.merged_base_branch))
    except Exception as exc:  # the readback below decides what happened
        logger.warning("factonio: child #%s was not confirmed retargeted: %s", number, exc)
    after = _read(entry, number)
    if after is None:
        return branch_kept(number, "a base change was sent, but its result could not be read")
    return child_outcome(parent, after, "the base change failed or was not confirmed")


def _blocked_one(entry: Mapping[str, Any], parent: ParentLanding, number: int, seen: Optional[ChangeSummary],
                 blocked: str) -> ChildOutcome:
    """A child this landing may not edit: its listed state after the merge, else (no longer listed) a live read."""
    child = seen if seen is not None else _read(entry, number)
    return branch_kept(number, f"{blocked}; its live state could not be read") if child is None \
        else child_outcome(parent, child, blocked)


def _branch_exists(entry: Mapping[str, Any], change_id: Any) -> Optional[bool]:
    try:
        return repo_forge(entry).source_branch_exists(repo_identity(entry), change_id, checkout=entry_checkout(entry))
    except Exception as exc:  # reporting only
        logger.warning("factonio: source branch of %s not read: %s", change_id, exc)
        return None


def protect_children(entry: Mapping[str, Any], parent: ParentLanding, before: Inventory, *,
                     delete_requested: bool) -> ChildProtection:
    """After ``parent``'s confirmed merge: retarget each eligible open child listed ``before`` the merge or now
    (GitHub only; GitLab keeps every base) and report every one of them, with the source branch always kept."""
    after = _listed(entry, parent)
    blocked = edit_refusal(parent, delete_requested=delete_requested, forge_edits=is_github(entry),
                           source_protected=before.source_protected)
    children = [
        _protect_one(entry, parent, n) if blocked is None else _blocked_one(entry, parent, n, after.rows.get(n), blocked)
        for n in sorted({*before.rows, *after.rows})
    ]
    return remote_report(
        parent, blocked=blocked, complete=before.complete and after.complete, children=children,
        branch_exists=_branch_exists(entry, parent.change_id) if source_refusal(parent) is None else None)


def local_protection(entry: Mapping[str, Any], branch: str, res: Mapping[str, Any], *,
                     delete_requested: bool) -> ChildProtection:
    """The report of ``branch``'s confirmed local landing, after its release (``res["worktree_cleanup"]``)."""
    return local_report(branch, res.get("worktree_cleanup") or {}, delete_requested=delete_requested,
                        branch_exists=_branch_exists(entry, branch))
