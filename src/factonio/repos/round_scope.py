"""Resolve a landing or reuse request from one ledger snapshot, including exact publication links."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Optional

from .. import ledger
from ..config.config import get_repo, resolve_repo_slug
from ..foundation.vocabulary import StateUnknown
from ..ledger.changes import CHANGE_EVENTS, builders
from ..ledger.publications import publication_rows
from ..verification.deferred_criteria import superseded_card_ids
from ..verification.pause import round_lane_ids
from ..verification.review_record import Round, reviews
from ..verification.rounds import (
    RoundRecord, RoundSubject, RoundTarget, SubjectClaim, on_round_target, resolve_subject, round_owner, subject_rounds,
)
from .roster_index import repo_spellings

Target = Mapping[str, Any]
Links = Mapping[str, list[tuple[str, str]]]


def landing_claim(workstream: Any = None, card_id: Any = None, panel_id: Any = None) -> SubjectClaim:
    """The caller's own claim (a blank value claims nothing). Never pass an inferred Card here."""
    return SubjectClaim(*(v.strip() if isinstance(v, str) and v.strip() else None for v in (workstream, card_id, panel_id)))


def published_branches(rows: Sequence[Mapping[str, Any]], pr_number: int) -> dict[str, list[tuple[str, str]]]:
    links: dict[str, list[tuple[str, str]]] = {}
    for row in rows:
        ev = row["evidence"]
        if row["decision"] == "publish_change" and row.get("result") == "published" \
                and ev.get("change_id") == pr_number and isinstance(ev.get("branch"), str):
            links.setdefault(ev["branch"], []).append((str(ev.get("head_sha") or "").lower(),
                                                       str(ev.get("base_branch") or "")))
    return links


def round_matches(ev: Mapping[str, Any], target: Target, links: Links) -> bool:
    if "branch" in target:
        return ev.get("pr_number") is None and ev.get("branch") == target["branch"]
    if ev.get("pr_number") == target["pr_number"]:
        return True
    branch = ev.get("branch")
    linked = links.get(branch, []) if ev.get("pr_number") is None and isinstance(branch, str) else []
    return (str(ev.get("head_sha") or "").lower(), str(ev.get("base_branch") or "")) in linked


def round_records(repo: str, slug: str, change: int | None, *, named: str | None = None, branch: str | None = None
                  ) -> tuple[list[RoundRecord], dict[str, Round]]:
    """The Repository's reviews. One whose start is unconfirmed stops a read about its own Change or ``branch``, and no other."""
    streams = ledger.histories(("round.opened", "action.requested"))
    entry = get_repo(repo)
    names = {*repo_spellings(entry or {"repo": repo}), repo, slug} - {""}
    links = published_branches(publication_rows(streams.values(), names, complete=True), change) if change else {}
    index: dict[str, Round] = {}
    records = []

    def belongs(data: Mapping[str, Any]) -> bool:
        # After deregistration only the recorded full name identifies the Repository, not a guessed slug.
        return data["slug"] in names if entry else data["repo"].lower() == repo.lower()

    def relevant(data: Mapping[str, Any]) -> bool:
        # A caller's explicit Card can contradict the target even when it belongs to a different Repository.
        return belongs(data) or by_name(data)

    def by_name(data: Mapping[str, Any]) -> bool:
        return bool(named and (named in (data.get("panel_id"), data.get("parent")) or named in round_lane_ids(data)))

    target = {"pr_number": change} if change else {"branch": branch} if branch else None
    for events in streams.values():
        opened = [e.data for e in events if e.type == "round.opened" and relevant(e.data)]
        if not opened:
            continue
        concerned = any(target is None or by_name(data) or round_matches(data, target, links) for data in opened)
        for history in reviews(events, whole=concerned).values():
            for review in history:
                ev = review.opened.data
                if not relevant(ev):
                    continue
                rid = ev["round_id"]
                if rid in index:
                    raise ledger.LedgerUnavailable("Two reviews have the same identifier.")
                index[rid] = review
                linked = change and ev["pr_number"] is None and round_matches(ev, {"pr_number": change}, links)
                owner_slug = slug if belongs(ev) else ev["slug"]
                records.append(RoundRecord(rid, owner_slug, False, ev, tuple(round_lane_ids(ev)), review.opened.stream,
                                           parent=ev["parent"], linked_change=change if linked else None, seq=review.opened.seq))
    records.sort(key=lambda r: index[r.decision_id].opened.seq)
    return records, index


def reviewing_streams(repo: str, change: str | int) -> set[str]:
    records, _ = round_records(repo, resolve_repo_slug(repo), change if isinstance(change, int) else None,
                               branch=change if isinstance(change, str) else None)
    return {r.workstream for r in records if (r.linked_change or r.evidence["pr_number"] or r.evidence["branch"]) == change}


@dataclass(frozen=True)
class LandingRound:
    readable: bool = True
    refusal: Optional[str] = None
    problem: Optional[str] = None
    subject: Optional[RoundSubject] = None
    review: Round | None = None
    linked: bool = False
    round_ids: tuple[str, ...] = ()
    others: tuple[LandingRound, ...] = ()  # the other Units in the same change: each needs its own pass
    foreign_only: bool = False  # explain why no review counts, without selecting a foreign round

    @property
    def row(self) -> Mapping[str, Any] | None:
        return self.review.row if self.review else None


def read_landing_round(full_repo: str, target: Target, claim: Optional[SubjectClaim] = None, *,
                       require_unique_unit: bool = False) -> LandingRound:
    slug = resolve_repo_slug(full_repo)
    where = RoundTarget(slug, target.get("pr_number"), target.get("branch"))
    claim = claim or SubjectClaim()
    try:
        records, index = round_records(full_repo, slug, where.change, named=claim.card_id or claim.panel_id, branch=where.branch)
        names = {n.lower() for n in (*repo_spellings(get_repo(full_repo) or {"repo": full_repo}), full_repo, slug)}
        built = builders(ledger.histories(CHANGE_EVENTS), names, target.get("pr_number") or target["branch"])
    except (StateUnknown, ValueError, TypeError, KeyError, OSError):
        return LandingRound(readable=False)
    foreign_only = False
    if built:
        # Landing checks every builder, so it may pick one to judge first. A specialist
        # rerun spends one Unit's Retry: never infer that Unit by excluding other reviews.
        if require_unique_unit and claim.unit is None and not claim.unit_named:
            if resolve_subject(where, claim, records, ()).refusal:
                return LandingRound(refusal="The Unit to rerun cannot be determined. Name the Unit or use its rerun offer.")
        eligible = [r for r in records if round_owner(r) in built or not on_round_target(r, where)]
        on_target = [r for r in eligible if on_round_target(r, where)]
        foreign_only = not on_target and len(eligible) < len(records)
        records = eligible
        mine = [r for r in on_target if claim.workstream in (None, r.workstream)]
        if mine and not (claim.card_id or claim.panel_id or claim.unit or claim.unit_named):
            claim = replace(claim, unit=round_owner(mine[-1])[1], workstream=mine[-1].workstream, unit_named=True)
    decision = resolve_subject(where, claim, records, ())
    if not decision.subject:
        return LandingRound(refusal=decision.refusal, foreign_only=foreign_only)
    found = _newest_round(records, index, decision.subject, decision.refusal)
    owners = built or dict.fromkeys(round_owner(r) for r in records if on_round_target(r, where)
                                    and found.review and r.evidence["head"] == found.review.opened.data["head"])
    return replace(found, others=tuple(_newest_round(records, index, RoundSubject(where, *o)) for o in owners
                                       if o != (decision.subject.workstream, decision.subject.unit)))


def _local_refusal(review: Round, earlier: Sequence[Round]) -> str | None:
    """A later local pass cannot erase a standard rejection on the same patch or drop a deferred check."""
    data = review.opened.data
    current = [dict(c.vote(review.opened), base=data["base"], created_at=review.opened.seq,
                    metadata=c.report.data, panel_id=data.get("panel_id")) for c in review.checks if c.report]
    for old in earlier:
        previous = old.opened.data
        if previous.get("panel_id") or previous["head"].lower() != data["head"].lower():
            continue
        for check in old.checks:
            if not check.report or check.verdict not in ("reject", "inconclusive"):
                continue
            lane = dict(check.vote(old.opened), base=previous["base"], created_at=old.opened.seq, metadata=check.report.data)
            if check.card not in superseded_card_ids([lane, *current]):
                return (f"Earlier checks rejected or were inconclusive at this commit: {check.card} ({check.verdict}). "
                        "Resolve the finding or carry the deferred checks forward before publishing or landing.")
    return None


def _newest_round(records: Sequence[RoundRecord], index: Mapping[str, Round], subject: RoundSubject, refusal: Optional[str] = None
                  ) -> LandingRound:
    mine = subject_rounds(records, subject)
    if not mine:
        return LandingRound(subject=subject)
    record = mine[-1]
    review = index[record.decision_id]
    problem = None
    if not review.newest:
        problem = "A newer review of this Unit covers another target. Run Verify again."
    elif not review.current:
        problem = "The review does not cover the current plan. Run Verify again."
    elif review.passed and review.opened.data["pr_number"] is None:
        earlier = [index[r.decision_id] for r in mine[:-1] if r.evidence.get("branch") == review.opened.data["branch"]]
        problem = _local_refusal(review, [old for old in earlier if old.current])  # judged what is promised now
    return LandingRound(refusal=refusal, problem=problem, subject=subject, review=review,
                        linked=record.linked_change is not None, round_ids=tuple(r.decision_id for r in reversed(mine)))
