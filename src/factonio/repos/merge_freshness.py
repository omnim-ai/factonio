"""Which merge-only Build a Change still owes a fresh Verify for (read-only). The rules are `verification.merge_only`'s;
which round governs is `round_scope`'s answer, never read again here."""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Optional, Sequence

from ..config.config import get_repo
from ..foundation.store_kanban import query_workstream_cards, resolve_kanban_db_path
from ..trail import decision_seq, merge_only_rows, query_decisions_in_append_order
from ..verification.findings_ledger import unit_builds
from ..verification.merge_only import Admission, FreshVerify, admissions, change_key, of_change, rigor_floor
from ..verification.rounds import RoundSubject, RoundTarget, governing_round, subject_rounds
from .build_records import recorded_target
from .forge import repo_identity
from .rebase_provenance import RebaseRequest, follow_updates, recorded_updates
from .round_scope import ROUND_DECISIONS, LandingRound, round_records, VerifyFacts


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


def _workstream_cards(workstream: str, facts: Optional[VerifyFacts]) -> tuple[Sequence[dict[str, Any]], Mapping[str, Any]]:
    if facts is not None:
        facts.require(workstream)
        return facts.cards, facts.runs
    status, tasks, runs = query_workstream_cards(resolve_kanban_db_path(None), workstream=workstream)
    if status != "ok":
        raise ValueError("the board cannot be read")
    return tasks, runs


def _merged_heads(owed: Admission, entry: Mapping[str, Any], facts: Optional[VerifyFacts]) -> set[str]:
    """Every head recorded for the Change since ``owed``: what its merge-only Build or a later Build of the Unit
    completed with, and the recorded base updates that continue one of them."""
    tasks, runs = _workstream_cards(owed.workstream, facts)
    builds = unit_builds(tasks, owed.unit)
    ids = [str(b["id"]) for b in builds]
    change_id = int(owed.change["change_id"])
    start = ids.index(owed.source_card_id) if owed.source_card_id in ids else len(ids)
    heads: set[str] = set()
    for build in builds[start:]:
        card_id = str(build["id"])
        head = owed.old_head_sha if card_id == owed.source_card_id else _completed_head(build, runs, change_id)
        if head is None:
            continue
        req = RebaseRequest(str(entry["repo"]), change_id, owed.workstream, card_id, head)
        chain = follow_updates(head, recorded_updates(req, entry, None if facts is None else facts.updates(head)))[1]  # newest first
        heads.update(chain[:chain.index(owed.old_head_sha)] if owed.old_head_sha in chain else chain)
    return heads


def _known_heads(owed: Admission, entry: Mapping[str, Any], facts: Optional[VerifyFacts]) -> frozenset[str]:
    """`_merged_heads`, worked out once however many rounds of a batch ask."""
    if facts is None:
        return frozenset(_merged_heads(owed, entry, None))
    if owed.decision_id not in facts.merged:
        facts.merged[owed.decision_id] = frozenset(_merged_heads(owed, entry, facts))
    return facts.merged[owed.decision_id]


def _completed_head(build: Mapping[str, Any], runs: Mapping[str, Any], change_id: int) -> Optional[str]:
    if build.get("status") != "done" and not (build.get("status") == "archived" and build.get("completed_at")):
        return None
    _, _, target = recorded_target(build, list(runs.get(build["id"]) or []), free_text=False)
    return target["head_sha"] if target["pr_number"] in (None, change_id) else None


def _owed(full_repo: str, change_id: int, facts: Optional[VerifyFacts] = None) -> tuple[Optional[Admission], Mapping[str, Any]]:
    """The newest merge-only admission of the Change (``None``: none) and its registered Repository."""
    rows = merge_only_rows() if facts is None else facts.merge_only
    if rows is None:
        raise ValueError("the merge-only Build records are unreadable")
    found = admissions(rows)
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


def _round_seq(row: Optional[Mapping[str, Any]], facts: Optional[VerifyFacts]) -> Optional[int]:
    if row is None:
        return None
    return decision_seq(str(row["id"])) if facts is None else row["seq"]


def fresh_verify_facts(full_repo: str, change_id: int, found: LandingRound,
                       facts: Optional[VerifyFacts] = None) -> Optional[FreshVerify]:
    """What the round ``found`` governs with proves about the fresh Verify a merge-only Build of this Change requires;
    ``None`` when the Change never had one. ``ValueError`` when the records cannot be read. ``facts`` answer for the
    stores when a batch already read them."""
    try:
        owed, entry = _owed(full_repo, change_id, facts)
        if owed is None:
            return None
        row = found.row
        return FreshVerify(
            owed, subject=None if found.subject is None else (found.subject.workstream, found.subject.unit),
            round_seq=_round_seq(row, facts),
            round_evidence={} if row is None else row["evidence"], merged_heads=_known_heads(owed, entry, facts))
    except (sqlite3.Error, OSError) as exc:
        raise ValueError(f"the merge-only Build records cannot be read ({type(exc).__name__})") from None
