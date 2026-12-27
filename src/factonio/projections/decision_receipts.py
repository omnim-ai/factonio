"""The owner's stored decisions served back (pure, zero I/O): ``decision_receipts`` of each Unit (the latest Retry decision
made on it and every override in force) and ``design_receipts`` of the Workstream (one per decided Design Card).

A receipt is read from its persisted Trail row by the exact binding that row records, so it outlives the question it
answered and never depends on a reply, a notification, the registry, the mode or what was started since. It permits nothing. ``why`` is the owner's own text with
withheld lines marked, or ``None`` when the row does not say the owner wrote it. ``None`` for a whole list means the
decisions could not be read, never that there are none.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from ..foundation.retry_decision import claims_review
from ..foundation.validators import is_full_sha
from ..metrics.design_decision import effective_rows
from ..metrics.workstream_summary import norm_phase
from ..verification.retry_assessment import assessed_build_id, valid_retry_decision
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


def _owner_wrote(row: Row, pins: Row) -> bool:
    """Is the why of a decision without a review scope proven to be the owner's own: given on the command line, or required
    because the choice directed the next Build when it was recorded (its pinned ``effect``)? The mode of today proves
    nothing; any other why may repeat the assessment."""
    return row.get("actor") == "cli" or pins.get("effect") == "directed_build"


def _sound_scope(scope: Row) -> bool:
    """Does a reviewed row hold every part of the target its receipt names?"""
    change, ids = scope.get("change"), scope.get("review_card_ids")
    if not isinstance(change, Mapping) or not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        return False
    number, branch, round_ = change.get("pr_number"), change.get("branch"), scope.get("round")
    named = type(number) is int and number > 0 if number is not None else isinstance(branch, str) and bool(branch.strip())
    return named and is_full_sha(scope.get("reviewed_head_sha")) and type(round_) is int and round_ > 0 \
        and safe_card_id(scope.get("build_card_id")) is not None


def _retry_receipt(row: Row, workstream: str, recorded: Row, roots: Sequence[str]) -> Receipt:
    """A sound decision with its whole recorded scope; an older one records none."""
    ev = row["evidence"]
    pins = {"assessment_card_id": safe_card_id(ev["assessment_card_id"])}
    if not claims_review(ev):
        return _receipt(row, "retry", ev["choice"], workstream, roots, owner_wrote=_owner_wrote(row, recorded), pins=pins, unit=ev["unit"])
    scope = ev["reviewed"]
    change = scope["change"]
    return _receipt(
        row, "retry", ev["choice"], workstream, roots, unit=ev["unit"],
        pins={**pins, "expected_run_id": ev["expected_run_id"], "terms_digest": ev["terms_digest"],
              "instructions": served_reason(ev.get("instructions"), WHY_MAX_LENGTH, roots)},
        card_id=scope["build_card_id"], change_id=change.get("pr_number") or change["branch"],
        base_branch=change.get("base_branch"), head_sha=scope["reviewed_head_sha"], round=scope["round"],
        review_ids=scope["review_card_ids"])


def _recorded_build(row: Row, recorded: Row, card: Optional[Row]) -> tuple[bool, Optional[str]]:
    """``(is the row one whole decision, the Build it was made on)``, from what was stored with it and its assessment Card
    (``None``: gone), never from what is registered or newest now."""
    ev = row["evidence"]
    unit = ev.get("unit")
    sound = valid_retry_decision(row, unit) and (
        card is None or assessment_stamps(card.get("body"))[1:] == (ev.get("workstream"), unit))
    if claims_review(ev):
        return sound and _sound_scope(ev["reviewed"]), str(ev["reviewed"].get("build_card_id")) if sound else None
    build = recorded.get("build")
    pinned = build.get("card_id") if isinstance(build, Mapping) else None
    found = pinned if isinstance(pinned, str) else assessed_build_id(card)
    return sound and found is not None, found


def _same_change(row: Row, unit: Row) -> Optional[bool]:
    """Was the decision made on the Change of the served ``unit``? ``None``: the row does not say."""
    scope = row["evidence"].get("reviewed")
    if not isinstance(scope, Mapping) or not _sound_scope(scope):
        return None
    number = scope["change"].get("pr_number")
    return bool(unit["number"] == number if number is not None else unit["key"] == f"local:{scope['change']['branch']}")


def _retry_receipts(facts: WorkstreamFacts, units: Sequence[Row]) -> dict[int, Optional[Receipt]]:
    """The newest stored Retry decision made on each served Unit, by its place in ``units``: the one that holds the Build it
    was recorded on. ``None``: a decision is stored that may be that Unit's and cannot be read or placed."""
    inp = facts.retry
    if inp is None or not inp.stored:
        return {}
    tasks = {str(t.get("id")): t for t in inp.tasks}
    holder = {str(c.get("id")): n for n, unit in enumerate(units) for c in unit["cards"]}
    out: dict[int, Optional[Receipt]] = {}
    for row in inp.stored:
        ev, recorded = row["evidence"], inp.pins.get(str(row["id"]), {})
        if ev.get("workstream", facts.workstream) != facts.workstream:
            continue
        sound, build = _recorded_build(row, recorded, tasks.get(str(ev.get("assessment_card_id"))))
        receipt = _retry_receipt(row, facts.workstream, recorded, facts.host_roots) if sound else None
        if build in holder:
            out[holder[build]] = receipt
            continue
        near = {holder[b["id"]] for b in facts.builds if b["unit"] == ev["unit"] and b["id"] in holder} \
            if "unit" in ev else set(range(len(units)))
        for n in near:
            same = _same_change(row, units[n])
            if same is not False:
                out[n] = receipt if same else None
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
    """Each served Unit of ``details`` with its ``decision_receipts``, the Retry decision first. ``units``: their rows."""
    rows = facts.receipt_rows
    if rows is None:
        return [{**detail, "decision_receipts": None} for detail in details]
    retries, out = _retry_receipts(facts, units), []
    for n, (detail, unit) in enumerate(zip(details, units, strict=True)):
        signed, retry = _overrides(unit, detail["key"], facts, rounds[n], rows), retries.get(n)
        unread = signed is None or n in retries and retry is None
        out.append({**detail, "decision_receipts": None if unread else [*([retry] if retry else []), *(signed or ())]})
    return out


def design_receipts(facts: WorkstreamFacts) -> Optional[list[Receipt]]:
    """The effective decision stored on each Design Card of the Workstream, archived ones too, in Trail order: only a row naming that exact
    Card counts, never one that names none. It says what was decided, not that anything was notified or started."""
    if facts.receipt_rows is None:
        return None
    cards = facts.design_ids | {str(c.get("id")) for c in facts.cards if norm_phase(c) == "design"}
    rows = [r for r in facts.receipt_rows.values() if r.get("workstream") == facts.workstream]
    return [_receipt(row, "design", choice, facts.workstream, facts.host_roots, card_id=safe_card_id(card_id))
            for card_id, (choice, row) in effective_rows(rows).items() if card_id in cards]
