"""Absorbed stacked Changes (#620): the one pure decision whether a direct stacked child, merged by its forge into the
parent's head branch, was delivered by the parent's verified landing on the default branch.

Pure: the facts are gathered by `repos.absorbed_stack` (Trail, board, forge and Git reads); nothing here reads or
writes anything. Unavailable or conflicting evidence never yields credit.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable, Optional

from ..foundation.ports import ChangeMerge
from ..foundation.validators import full_sha_or_none, is_full_sha
from ..verification.land_gate import VerifyOutcome


@dataclass(frozen=True)
class ParentLanding:
    """The confirmed parent landing in the registered ``repo``: its gated, landed full ``head_sha`` from
    ``head_branch`` onto the gated ``base_branch``, the forge's ``merged_at`` and ``verified_head_sha`` (the head its own Verify
    passed at exactly, else ``None``), the repository its head branch lives in as its forge attested it
    (``head_repository``, ``is_cross_repository``; ``None``: unknown), and what the forge attested after the merge:
    its destination ``merged_base_branch`` and the trunk commit ``merge_commit_sha`` (``None``: not attested)."""

    change_id: Any
    head_branch: Any
    head_sha: Any
    base_branch: Any
    default_branch: Any
    merged_at: Any
    verified_head_sha: Any
    repo: Any = None
    head_repository: Any = None
    is_cross_repository: Any = None
    merged_base_branch: Any = None
    merge_commit_sha: Any = None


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


@dataclass(frozen=True)
class IdentityRecord:
    """One recorded identity claim about a Change, exactly as recorded (``None`` / ``""``: not recorded): a Build
    run's handoff or one publication row, with its repository, Change numbers and raw Change URLs. ``unreadable``: a
    recorded handoff that cannot be read, so its claim is unknown."""

    repo: Any
    numbers: tuple[Any, ...]
    urls: tuple[Any, ...]
    unreadable: bool = False


# Any URL that reads as a Change of some repository path on any scheme, host or forge, in any letter case: only to
# find the records that name a Change, never to accept one (`identity_refusal` requires the exact canonical URL).
_ANY_CHANGE_URL = re.compile(r"\A[a-z][a-z0-9+.-]*://[^/]+/(.+?)/(?:pulls?|-/merge_requests)/([0-9]+)(?:[/?#].*)?\Z",
                             re.IGNORECASE | re.DOTALL)


def _recorded(value: Any) -> bool:
    return value is not None and value != ""


def _url_names(url: Any, repo: str, number: int) -> bool:
    m = _ANY_CHANGE_URL.match(url) if isinstance(url, str) else None
    return m is not None and m.group(1).lower() == repo.lower() and int(m.group(2)) == number


def names_change(record: IdentityRecord, repo: str, number: int, card_repo: Any = None) -> bool:
    """Whether ``record`` names Change ``number`` of ``repo``: by its repository (else ``card_repo``, its Card's
    trusted stamp) in any letter case and one of its numbers, or by any URL that reads as that Change anywhere."""
    claimed = record.repo if _recorded(record.repo) else card_repo
    if isinstance(claimed, str) and claimed.lower() == repo.lower() \
            and any(is_change_number(n) and n == number for n in record.numbers):
        return True
    return any(_url_names(u, repo, number) for u in record.urls)


def identity_refusal(canonical_url: Optional[str], repo: str, number: int,
                     records: Iterable[IdentityRecord]) -> Optional[str]:
    """Why ``records`` (all the identity evidence recorded for Change ``number`` of the registered ``repo``) do not
    agree; ``None``: every recorded item does. Each recorded repository must be exactly ``repo``, each number exactly
    ``number`` and each URL exactly ``canonical_url`` (the registered forge's URL of that Change; with none, any
    recorded URL refuses): one conflicting or unreadable item refuses, whatever its order or age."""
    for record in records:
        if record.unreadable:
            return "a record cannot be read"
        if _recorded(record.repo) and record.repo != repo:
            return "a record names another repository"
        if any(_recorded(n) and not (is_change_number(n) and n == number) for n in record.numbers):
            return "a record names another Change number"
        if any(_recorded(u) and (canonical_url is None or u != canonical_url) for u in record.urls):
            return "a record names another Change URL"
    return None


def is_branch(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip()


def is_change_number(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def merge_is_head(merge_sha: Any, head_sha: Any) -> Optional[bool]:
    """Whether the child merge commit is exactly the parent head: both must be valid full commit ids (``None``
    otherwise: nothing is proven); ``False`` only means ancestry is still to be proven."""
    merge, head = full_sha_or_none(merge_sha), full_sha_or_none(head_sha)
    return None if merge is None or head is None else merge == head


def head_in_repository(parent: ParentLanding) -> bool:
    """Whether the forge attests that ``parent``'s head branch lives in its registered repository."""
    return parent.is_cross_repository is False and isinstance(parent.repo, str) and bool(parent.repo) \
        and isinstance(parent.head_repository, str) and parent.head_repository.lower() == parent.repo.lower()


def parent_refusal(parent: ParentLanding) -> Optional[str]:
    """Why ``parent`` cannot deliver a stacked child (``None``: it can)."""
    if not is_change_number(parent.change_id):
        return "the parent is not a numbered Change"
    if not is_full_sha(parent.head_sha) or parent.verified_head_sha != parent.head_sha:
        return "the parent's Verify did not pass at its exact landed head"
    if not is_branch(parent.default_branch) or parent.base_branch != parent.default_branch \
            or parent.merged_base_branch != parent.default_branch:
        return "the parent did not land on the default branch"
    if not is_full_sha(parent.merge_commit_sha):
        return "the forge attests no parent merge or squash commit"
    if not is_branch(parent.head_branch) or parent.head_branch == parent.default_branch:
        return "the parent's head branch is unknown"
    if not head_in_repository(parent):
        return "the parent's head branch is not in the registered repository"
    if forge_instant(parent.merged_at) is None:
        return "the parent's merge time is unknown"
    return None


def child_refusal(parent: ParentLanding, child: ChangeMerge) -> Optional[str]:
    """Why ``child``'s forge merge record (`ports.ChangeMerge`) cannot be credited to ``parent``'s landing, before any ancestry check."""
    if not is_change_number(child.change_id) or child.change_id == parent.change_id:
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
