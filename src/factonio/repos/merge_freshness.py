"""Which merge-only Build a Change still owes a fresh Verify for (read-only). The rules are `verification.merge_only`'s;
which round governs is `round_scope`'s answer, never read again here."""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Optional

from ..config.config import get_repo
from .. import ledger
from ..foundation.validators import full_sha_or_none
from ..ledger.builds import UnitBuilds, builds
from ..trail import decision_seq, merge_only_rows, query_decisions_in_append_order
from ..verification.merge_only import Admission, FreshVerify, admissions, change_key, of_change, rigor_floor
from ..verification.rounds import RoundSubject, RoundTarget, governing_round, subject_rounds
from .forge import repo_identity
from .rebase_core import RebaseRequest, follow_updates
from .rebase_provenance import recorded_updates
from .round_scope import ROUND_DECISIONS, LandingRound, round_records


def required_rigor(entry: Mapping[str, Any], change_id: int, workstream: str, unit: Optional[str], configured: str,
                   earlier: list[Admission]) -> str:
    """The `rigor_floor` of the Unit's next Verify of this Change; a round that cannot be read counts as high."""
    slug = str(entry["slug"])
    rows = query_decisions_in_append_order(ROUND_DECISIONS, workstream=None)
    records = round_records(rows, str(entry["repo"]), slug, change_id)
    subject = RoundSubject(RoundTarget(slug, change_id, None), workstream, unit)
    governing = governing_round(records, subject)
    recorded = [governing.record] if governing.record is not None else subject_rounds(records, subject)[-1:]
    last: Optional[Mapping[str, Any]] = {} if governing.refusal else recorded[0].evidence if recorded else None
    return rigor_floor(configured, last, [a for a in earlier if (a.workstream, a.unit) == (workstream, unit)])


def _merged_heads(owed: Admission, entry: Mapping[str, Any]) -> set[str]:
    """Every head recorded for the Change since ``owed``: what its merge-only Build or a later Build of the Unit
    completed with, and the recorded base updates that continue one of them."""
    history = builds(ledger.read(owed.workstream)).get(owed.unit, UnitBuilds()).attempts
    ids = [a.card_id for a in history]
    change_id = int(owed.change["change_id"])
    start = ids.index(owed.source_card_id)
    heads: set[str] = set()
    for attempt in history[start:]:
        card_id = attempt.card_id
        report = attempt.report.data if attempt.report else {}
        if report.get("change_id") not in (None, change_id) or attempt.start.data["repo"].lower() != owed.change["repo"]:
            continue
        head = owed.old_head_sha if card_id == owed.source_card_id else full_sha_or_none(report.get("head"))
        if head is None:
            continue
        req = RebaseRequest(str(entry["repo"]), change_id, owed.workstream, card_id, head)
        chain = follow_updates(head, recorded_updates(req, entry))[1]  # newest first
        heads.update(chain[:chain.index(owed.old_head_sha)] if owed.old_head_sha in chain else chain)
    return heads


def _owed(full_repo: str, change_id: int) -> tuple[Optional[Admission], Mapping[str, Any]]:
    """The newest merge-only admission of the Change (``None``: none) and its registered Repository."""
    found = admissions(merge_only_rows())
    if not any(a.change["change_id"] == change_id and a.change["repo"] == full_repo.lower() for a in found):
        return None, {}
    entry = get_repo(full_repo)
    if entry is None:
        raise ValueError("its Repository is not registered")
    mine = of_change(found, change_key(repo_identity(entry), change_id))
    return (mine[-1] if mine else None), entry


def owes_fresh_verify(full_repo: str, change_id: int) -> bool:
    """Whether this Change ever had a merge-only Build, so only a round of its live head counts; unreadable records say so."""
    try:
        return _owed(full_repo, change_id)[0] is not None
    except (sqlite3.Error, OSError, ValueError):
        return True


def fresh_verify_facts(full_repo: str, change_id: int, found: LandingRound) -> Optional[FreshVerify]:
    """What the round ``found`` governs with proves about the fresh Verify a merge-only Build of this Change requires;
    ``None`` when the Change never had one. ``ValueError`` when the records cannot be read."""
    try:
        owed, entry = _owed(full_repo, change_id)
        if owed is None:
            return None
        row = found.row
        return FreshVerify(
            owed, subject=None if found.subject is None else (found.subject.workstream, found.subject.unit),
            round_seq=None if row is None else decision_seq(str(row["id"])),
            round_evidence={} if row is None else row["evidence"], merged_heads=frozenset(_merged_heads(owed, entry)))
    except (ledger.LedgerUnavailable, sqlite3.Error, OSError) as exc:
        raise ValueError(f"the merge-only Build records cannot be read ({type(exc).__name__})") from None
