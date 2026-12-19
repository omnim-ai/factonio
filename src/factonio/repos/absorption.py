"""Absorbed stacked Changes (#620): the one pure decision whether a direct stacked child, merged by its forge into the
parent's head branch, was delivered by the parent's verified landing on the default branch.

Pure: the facts are gathered by `repos.absorbed_stack` (Trail, board, forge and Git reads); nothing here reads or
writes anything. Unavailable or conflicting evidence never yields credit.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable, Optional

from ..foundation.ports import ChangeMerge
from ..foundation.validators import is_full_sha
from ..verification.land_gate import VerifyOutcome


@dataclass(frozen=True)
class ParentLanding:
    """The confirmed parent landing: its gated, landed full ``head_sha`` from ``head_branch`` onto ``base_branch``,
    the forge's ``merged_at`` and ``verified_head_sha`` (the head its own Verify passed at exactly, else ``None``)."""

    change_id: Any
    head_branch: Any
    head_sha: Any
    base_branch: Any
    default_branch: Any
    merged_at: Any
    verified_head_sha: Any


def forge_instant(value: Any) -> Optional[datetime]:
    """A forge timestamp with an explicit UTC offset (``Z`` or ``+hh:mm``) as an aware `datetime`, else ``None``:
    a naive, blank, padded or non-text value is never guessed."""
    if not isinstance(value, str) or not value or value != value.strip():
        return None
    try:
        instant = datetime.fromisoformat(value)
    except ValueError:
        return None
    return instant if instant.utcoffset() is not None else None


def exact_verified_head(outcome: VerifyOutcome, *, countersigned: bool, head_sha: Any,
                        allow_patch_continuity: bool) -> Optional[str]:
    """``head_sha`` when ``outcome`` is a clean pass at exactly that head: tracked, unheld, not countersigned and not
    bound through patch continuity to another SHA; else ``None``. Positive proof only when ``outcome`` was read
    requiring every deciding Verdict, or the round, to name that head (`publish_verify.verify_state_outcome`
    ``pinned``): a legacy Verdict that recorded no head passes the gate but proves no head."""
    if outcome.refusal is not None or outcome.hold is not None or outcome.untracked or countersigned \
            or allow_patch_continuity:
        return None
    return head_sha if is_full_sha(head_sha) else None


def identity_conflict(canonical_url: Optional[str], recorded: Iterable[Any]) -> bool:
    """Whether any ``recorded`` Change URL (a Build handoff's or a publication row's raw value; ``None`` or ``""``:
    none recorded) is not exactly ``canonical_url``, the registered forge's URL of that Change: another forge, host,
    scheme, path, number or letter case, and any unreadable value, conflict. With no canonical URL every recorded one
    conflicts: identity is never inferred from the path and number alone."""
    urls = [u for u in recorded if u is not None and u != ""]
    return any(canonical_url is None or u != canonical_url for u in urls)


def _branch(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip()


def _number(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def parent_refusal(parent: ParentLanding) -> Optional[str]:
    """Why ``parent`` cannot deliver a stacked child (``None``: it can)."""
    if not _number(parent.change_id):
        return "the parent is not a numbered Change"
    if not is_full_sha(parent.head_sha) or parent.verified_head_sha != parent.head_sha:
        return "the parent's Verify did not pass at its exact landed head"
    if not _branch(parent.default_branch) or parent.base_branch != parent.default_branch:
        return "the parent did not land on the default branch"
    if not _branch(parent.head_branch) or parent.head_branch == parent.default_branch:
        return "the parent's head branch is unknown"
    if forge_instant(parent.merged_at) is None:
        return "the parent's merge time is unknown"
    return None


def child_refusal(parent: ParentLanding, child: ChangeMerge) -> Optional[str]:
    """Why ``child``'s forge merge record (`ports.ChangeMerge`) cannot be credited to ``parent``'s landing, before any ancestry check."""
    if not _number(child.change_id) or child.change_id == parent.change_id:
        return "the child is not a distinct numbered Change"
    if child.state != "merged":
        return "the child is not merged"
    if child.is_cross_repository is not False:
        return "the child is not from the same repository"
    if child.base_branch != parent.head_branch or child.head_branch == parent.head_branch:
        return "the child did not merge into the parent's head branch"
    if not is_full_sha(child.merge_sha):
        return "the forge attests no child merge commit"
    child_at, parent_at = forge_instant(child.merged_at), forge_instant(parent.merged_at)
    if child_at is None or parent_at is None:
        return "a merge time is unknown"
    if child_at > parent_at:
        return "the child merged after the parent landed"
    return None


def absorption_refusal(parent: ParentLanding, child: ChangeMerge, merge_in_parent_head: Optional[bool]) -> Optional[str]:
    """Why ``child`` was not delivered by ``parent``'s landing (``None``: it was). ``merge_in_parent_head`` is whether
    the child's merge commit equals or is an ancestor of the parent's landed head (``None``: unknown)."""
    refusal = parent_refusal(parent) or child_refusal(parent, child)
    if refusal is None and merge_in_parent_head is not True:
        refusal = "the child merge commit is not in the parent's landed head"
    return refusal
