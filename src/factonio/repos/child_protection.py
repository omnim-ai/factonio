"""Open stacked children of a landed Change (#737): the one pure decision which of them move to the branch their parent
merged into, and the ``child_protection`` report shared by the land result and its ``land_change`` row.

Pure: `repos.land_children` gathers the forge facts and performs the edits. No forge offers a branch delete conditioned
on both the head SHA and the absence of open children, so a confirmed landing always keeps a remote source branch.
"""

from __future__ import annotations

from typing import Any, Iterable, Literal, Mapping, Optional, TypedDict, Union

from ..foundation.ports import ChangeMerge, ChangeSummary
from .absorption import ParentLanding, head_in_repository, is_branch, is_change_number

Child = Union[ChangeMerge, ChangeSummary]


class ChildOutcome(TypedDict):
    """One direct child: ``retargeted`` only when it was read back open on the parent's actual destination;
    ``base_branch`` is its observed base (``None``: unknown)."""
    change_id: int
    outcome: Literal["retargeted", "branch_kept"]
    base_branch: Optional[str]
    reason: str


class ChildProtection(TypedDict):
    """What a merged landing did about its source branch and the open Changes based on it. ``branch_action`` is
    Factonio's own action. A remote landing never deletes the branch, so it reads ``kept`` even when the branch could
    not be read, and ``unknown`` only when the forge says it is gone. A local landing reads ``deleted`` only with proof,
    and ``unknown`` when the branch is gone without it or could not be read."""
    branch_action: Literal["kept", "deleted", "unknown"]
    reason: str
    discovery: Literal["complete", "incomplete", "not_applicable"]
    children: list[ChildOutcome]


def source_refusal(parent: ParentLanding) -> Optional[str]:
    """Why no Change of the registered repository can be matched to ``parent``'s head branch (``None``: it can): a
    same-named branch there is another branch when the head is a fork's or unknown."""
    if not is_branch(parent.head_branch) or not head_in_repository(parent):
        return "the source branch is not confirmed to be in this repository"
    return None


def direct_children(parent: ParentLanding, listed: Iterable[ChangeSummary]) -> tuple[dict[int, ChangeSummary], bool]:
    """``({Change number: row}, complete)`` of the open Changes based on ``parent``'s head branch; a row without a
    usable number or base makes the list incomplete."""
    found: dict[int, ChangeSummary] = {}
    complete = True
    for row in listed:
        if not is_change_number(row.change_id) or not is_branch(row.base_branch):
            complete = False
        elif row.change_id != parent.change_id and awaits_move(parent, row):
            found[int(row.change_id)] = row
    return found, complete


def edit_refusal(parent: ParentLanding, *, delete_requested: bool, forge_edits: bool,
                 source_protected: Optional[bool]) -> Optional[str]:
    """Why this landing edits no child at all (``None``: each one is judged on its own). Open Changes based on a
    long-lived branch (the default branch, or one the forge protects) are not stacked on the parent."""
    if not delete_requested:
        return "the landing asked to keep the source branch"
    if not forge_edits:
        return "landings on this forge keep the source branch instead of moving its children"
    if not is_branch(parent.merged_base_branch):
        return "the forge did not confirm which branch the parent merged into"
    if parent.merged_base_branch != parent.base_branch:
        return "the parent merged into another branch than the approved one"
    if not is_branch(parent.default_branch) or parent.head_branch in (parent.default_branch, parent.base_branch):
        return "the source branch is, or may be, a permanent branch"
    if source_refusal(parent) is not None:
        return source_refusal(parent)
    if source_protected is None:
        return "the forge did not say whether the source branch is protected, so it may be a long-lived branch"
    if source_protected:
        return "the source branch is protected on the forge, so it is a long-lived branch"
    return None


def awaits_move(parent: ParentLanding, child: Child) -> bool:
    """Whether ``child`` is open and still based on the source branch."""
    return child.state == "open" and child.base_branch == parent.head_branch


def move_refusal(parent: ParentLanding, child: Child) -> Optional[str]:
    """Why this one child cannot be based on the parent's destination (``None``: it can)."""
    if child.head_branch == parent.merged_base_branch and child.is_cross_repository is not True:
        return "it comes from the branch the parent merged into"
    return None


def branch_kept(number: int, reason: str, base_branch: Optional[str] = None) -> ChildOutcome:
    return {"change_id": number, "outcome": "branch_kept", "base_branch": base_branch or None, "reason": reason}


def child_outcome(parent: ParentLanding, child: Child, why_kept: str) -> ChildOutcome:
    """The outcome of ``child`` as last read; ``why_kept`` explains one still based on the source branch."""
    number, base = int(child.change_id), child.base_branch
    if child.state != "open":
        return branch_kept(number, f"observed {child.state} after the landing; Factonio did not change its state", base)
    if awaits_move(parent, child):
        return branch_kept(number, why_kept, base)
    if is_branch(base) and base == parent.merged_base_branch:
        return {"change_id": number, "outcome": "retargeted", "base_branch": base,
                "reason": "confirmed open on the branch the parent merged into"}
    return branch_kept(number, "its base was changed elsewhere, so it was left alone", base)


def _kept_reason(parent: ParentLanding, blocked: Optional[str], complete: bool, children: list[ChildOutcome]) -> str:
    unresolved = sum(c["outcome"] == "branch_kept" for c in children)
    unlisted = None if complete else "the forge gave no complete list of the open Changes based on it"
    found = [blocked, source_refusal(parent) or unlisted,
             f"{unresolved} child Change(s) were not moved" if unresolved and blocked is None else None]
    return "; ".join(dict.fromkeys(r for r in found if r)) or "a new child could still target it, and no forge delete rules that out"


def remote_report(parent: ParentLanding, *, blocked: Optional[str], complete: bool, children: list[ChildOutcome],
                  branch_exists: Optional[bool]) -> ChildProtection:
    """The report of a confirmed GitHub / GitLab landing, which never deletes the source branch. ``branch_exists`` is
    the forge's answer after the landing (``None``: not known)."""
    why = _kept_reason(parent, blocked, complete, children)
    gone = branch_exists is False
    return {
        "branch_action": "unknown" if gone else "kept",
        "reason": f"the source branch is gone, and Factonio did not delete it; {why}" if gone
        else f"Factonio kept the source branch: {why}",
        "discovery": "complete" if complete else "incomplete",
        "children": sorted(children, key=lambda c: c["change_id"]),
    }


def _local_kept_reason(branch: str, cleanup: Mapping[str, Any], delete_requested: bool) -> str:
    if not delete_requested:
        return "the landing asked to keep the source branch"
    held = [str(h["reason"]) for h in cleanup.get("held") or [] if h.get("branch") == branch and h.get("reason")]
    return "; ".join(held) or "its release failed (see worktree_cleanup)"


def local_report(branch: str, cleanup: Mapping[str, Any], *, delete_requested: bool,
                 branch_exists: Optional[bool]) -> ChildProtection:
    """The report of a confirmed local landing: other branches name no parent, so there are no children to find.
    ``cleanup`` is the release's `WorktreeCleanup`; only its ``branches_deleted`` proves the deletion."""
    action: Literal["kept", "deleted", "unknown"]
    if branch_exists:
        action, reason = "kept", _local_kept_reason(branch, cleanup, delete_requested)
    elif any(d.get("branch") == branch for d in cleanup.get("branches_deleted") or []):
        action, reason = "deleted", "the landed branch was released at its exact landed commit"
    else:
        action, reason = "unknown", "the branch could not be confirmed kept or deleted by this landing"
    return {"branch_action": action, "reason": reason, "discovery": "not_applicable", "children": []}
