"""The owner's stored decisions served back (pure, zero I/O): ``decision_receipts`` of each Unit (its latest Retry decision
and every override in force) and ``design_receipts`` of the Workstream (one per decided Design Card).

A receipt is read from its persisted Trail row by the exact binding that row records, so it outlives the question it
answered and never depends on a reply, a notification or what was started since. ``why`` is the owner's own text with
withheld lines marked, or ``None`` when the row does not say the owner wrote it. ``None`` for a whole list means the
decisions could not be read, never that there are none.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from ..foundation.retry_decision import claims_review
from ..foundation.vocabulary import DESIGN_DECISION_CHOICES
from ..metrics.design_decision import effective_choices
from ..metrics.workstream_summary import norm_phase
from ..verification.findings_ledger import unit_builds
from ..verification.panel import classify_phase_from_card, parse_unit_slug
from ..verification.retry_assessment import decision_effect, valid_retry_decision
from ..verification.review_correction import assessment_stamps
from .actions import WHY_MAX_LENGTH
from .served import served_reason, served_text
from .workstream_units import WorkstreamFacts, safe_card_id

OWNER_ACTORS = ("human", "cli")
_NO_TARGET: Mapping[str, Any] = {"unit": None, "card_id": None, "change_id": None, "base_branch": None, "head_sha": None,
                                 "round": None, "review_ids": []}
_NO_PINS: Mapping[str, Any] = {"assessment_card_id": None, "expected_run_id": None, "terms_digest": None,
                               "instructions": None}
Row = Mapping[str, Any]
Receipt = dict[str, Any]


def _receipt(row: Row, kind: str, choice: str, workstream: str, roots: Sequence[str], *, owner_wrote: bool = True,
             pins: Optional[Row] = None, **target: Any) -> Receipt:
    why = served_reason(row.get("why"), WHY_MAX_LENGTH, roots) if owner_wrote and row.get("actor") in OWNER_ACTORS else None
    return {"decision_id": str(row["id"]), "kind": kind, "choice": choice, "why": why,
            "target": {"repo": served_text(row.get("repo_slug"), roots=roots), "workstream": workstream, **_NO_TARGET, **target},
            **_NO_PINS, **(pins or {})}


def _retry_receipt(row: Row, workstream: str, mode: Optional[str], roots: Sequence[str]) -> Receipt:
    """A reviewed decision with its whole recorded scope. An older one records no scope, and its why is the owner's only
    where the owner had to type it (`decision_effect`, or on the command line); elsewhere it repeats the assessment."""
    ev = row["evidence"]
    pins = {"assessment_card_id": safe_card_id(ev["assessment_card_id"])}
    if not claims_review(ev):
        typed = row.get("actor") == "cli" or decision_effect(mode, ev["choice"]) == "directed_build"
        return _receipt(row, "retry", ev["choice"], workstream, roots, owner_wrote=typed, pins=pins, unit=ev["unit"])
    scope = ev["reviewed"]
    change = scope.get("change") or {}
    return _receipt(
        row, "retry", ev["choice"], workstream, roots, unit=ev["unit"],
        pins={**pins, "expected_run_id": ev["expected_run_id"], "terms_digest": ev["terms_digest"],
              "instructions": served_reason(ev.get("instructions"), WHY_MAX_LENGTH, roots)},
        card_id=scope.get("build_card_id"), change_id=change.get("pr_number") or change.get("branch"),
        base_branch=change.get("base_branch"), head_sha=scope.get("reviewed_head_sha"), round=scope.get("round"),
        review_ids=list(scope.get("review_card_ids") or ()))


def _retry_receipts(facts: WorkstreamFacts) -> list[tuple[list[str], Receipt]]:
    """``(the Unit's Build ids, newest first, its newest stored decision)`` of every stamped Unit that has one: a row of
    exactly this Repository and Workstream whose assessment Card is stamped for the same Unit."""
    inp = facts.retry
    if inp is None or inp.repo is None or not inp.decisions:
        return []
    bodies = {str(t.get("id")): t.get("body") for t in inp.tasks}
    out = []
    for unit in {parse_unit_slug(t.get("body")) for t in inp.tasks if classify_phase_from_card(t) == "build"}:
        rows = [r for r in inp.decisions if valid_retry_decision(r, unit) and r.get("repo_slug") == inp.repo.get("slug")
                and r["evidence"].get("workstream") == facts.workstream
                and assessment_stamps(bodies.get(str(r["evidence"]["assessment_card_id"])))
                == (inp.repo.get("repo"), facts.workstream, unit)]
        if rows:
            out.append(([str(b["id"]) for b in reversed(unit_builds(inp.tasks, unit))],
                        _retry_receipt(rows[-1], facts.workstream, inp.mode, facts.host_roots)))
    return out


def _round_of(ids: set[str], panel: Any, rounds: Sequence[Sequence[Row]]) -> Optional[int]:
    return max((n for n, cards in enumerate(rounds, 1) if any(
        str(c.get("id")) in ids or panel is not None and c.get("panel_id") == panel for c in cards)), default=None)


def _review_override(row: Row, facts: WorkstreamFacts, unit_key: str, rounds: Sequence[Sequence[Row]]) -> Receipt:
    ev = row.get("evidence") or {}
    ids, panel = [str(i) for i in ev.get("verify_card_ids") or ()], ev.get("panel_id")
    return _receipt(row, "review_override", "countersign", facts.workstream, facts.host_roots, unit=unit_key,
                    change_id=ev.get("change_id"), base_branch=ev.get("base_branch"), head_sha=ev.get("head_sha"),
                    round=_round_of(set(ids), panel, rounds), review_ids=[*ids, *([panel] if panel else [])])


def _specialist_override(row: Row, facts: WorkstreamFacts, unit_key: str, review: Row) -> Receipt:
    ev = row.get("evidence") or {}
    return _receipt(row, "specialist_override", "countersign_specialists", facts.workstream, facts.host_roots, unit=unit_key,
                    change_id=ev.get("change_id"), base_branch=ev.get("base_branch"), head_sha=ev.get("head_sha"),
                    round=(review.get("round") or {}).get("index"),
                    review_ids=[str(r["id"]) for r in ev.get("reviewers") or ()])


def _overrides(unit: Row, key: str, facts: WorkstreamFacts, rounds: Sequence[Sequence[Row]], rows: Mapping[str, Row]
               ) -> Optional[list[Receipt]]:
    """The overrides in force on ``unit``; ``None`` when one is and its stored row is not here."""
    review = unit.get("specialist_review") or {}
    builtin = str(unit["countersign_id"]) if unit["countersigned"] else None
    special = str(review["countersign_id"]) if review.get("state") == "countersigned" else None
    if any(found is not None and found not in rows for found in (builtin, special)):
        return None
    return [*([_review_override(rows[builtin], facts, key, rounds)] if builtin is not None else []),
            *([_specialist_override(rows[special], facts, key, review)] if special is not None else [])]


def with_receipts(details: Sequence[dict[str, Any]], units: Sequence[Row], facts: WorkstreamFacts,
                  rounds: Sequence[Sequence[Sequence[Row]]]) -> list[dict[str, Any]]:
    """Each served Unit of ``details`` with its ``decision_receipts``, the Retry decision first. ``units``: their rows.
    A Retry decision belongs to the served Unit that holds the newest Build of the stamped Unit it was made on."""
    rows = facts.receipt_rows
    holder = {str(c.get("id")): n for n, unit in enumerate(units) for c in unit["cards"]}
    retries: dict[int, list[Receipt]] = {}
    for builds, receipt in _retry_receipts(facts) if rows is not None else ():
        at = next((holder[b] for b in builds if b in holder), None)
        if at is not None:
            retries.setdefault(at, []).append(receipt)
    out = []
    for n, (detail, unit) in enumerate(zip(details, units, strict=True)):
        signed = None if rows is None else _overrides(unit, detail["key"], facts, rounds[n], rows)
        out.append({**detail, "decision_receipts": None if signed is None else [*retries.get(n, []), *signed]})
    return out


def design_receipts(facts: WorkstreamFacts) -> Optional[list[Receipt]]:
    """The effective decision stored on each Design Card of the Workstream, in Trail order: only a row naming that exact
    Card counts, never one that names none. It says what was decided, not that anything was notified or started."""
    if facts.receipt_rows is None:
        return None
    cards = {str(c.get("id")) for c in facts.cards if norm_phase(c) == "design"}
    rows = [r for r in facts.receipt_rows.values() if str(r.get("decision")).strip().lower() in DESIGN_DECISION_CHOICES
            and r.get("workstream") == facts.workstream]
    newest = dict[str, Receipt]()
    for card_id, choice in effective_choices(rows).items():
        row = next(r for r in reversed(rows) if r.get("card_id") == card_id and not r.get("is_superseded")
                   and DESIGN_DECISION_CHOICES[str(r["decision"]).strip().lower()] == choice)
        if card_id in cards:
            newest[card_id] = _receipt(row, "design", choice, facts.workstream, facts.host_roots, card_id=safe_card_id(card_id))
    return list(newest.values())
