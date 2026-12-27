"""The owner's stored decisions served back (pure, zero I/O): ``decision_receipts`` of each Unit (the latest Retry decision
made on it and every override in force) and ``design_receipts`` of the Workstream (one per decided Design Card).

A receipt is read from its persisted Trail row by the exact binding that row records, so it outlives the question it
answered and never depends on a reply, a notification, the registry, the mode or what was started since. It permits nothing. ``why`` is the owner's own text with
withheld lines marked, or ``None`` when the row does not say the owner wrote it. ``None`` for a whole list means the
decisions could not be read, never that there are none: a record that is malformed, or that what was stored with it
contradicts, is unavailable and never replaced by an older one or by the target of the Unit that shows it.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from ..foundation.retry_decision import claims_review
from ..foundation.validators import is_full_sha
from ..metrics.design_decision import effective_rows
from ..metrics.workstream_summary import norm_phase
from ..verification.panel import parse_json_dict
from ..verification.promise_wait import unit_builds
from ..verification.retry_assessment import assessed_build_id, valid_retry_decision
from ..verification.review_correction import assessment_stamps
from .actions import WHY_MAX_LENGTH
from .retry_options import RetryInputs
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


def _typed_target(change_id: Any, base: Any, head: Any, ids: Any) -> bool:
    """Has every part of a recorded target the type a receipt serves?"""
    named = change_id > 0 if type(change_id) is int else isinstance(change_id, str) and bool(change_id.strip())
    return named and (base is None or isinstance(base, str) and bool(base.strip())) and is_full_sha(head) \
        and isinstance(ids, list) and all(isinstance(i, str) for i in ids)


def _change_of(scope: Any) -> Any:
    """The typed Change a reviewed scope names (a number, else a branch), ``None`` unless the whole target is sound."""
    change, round_ = _part(scope, "change"), _part(scope, "round")
    number = _part(change, "pr_number")
    named = _part(change, "branch") if number is None else number if type(number) is int else None
    return named if type(round_) is int and round_ > 0 and safe_card_id(_part(scope, "build_card_id")) is not None and _typed_target(
        named, _part(change, "base_branch"), _part(scope, "reviewed_head_sha"), _part(scope, "review_card_ids")) else None


def _part(value: Any, *keys: str) -> Any:
    for key in keys:
        value = value.get(key) if isinstance(value, Mapping) else None
    return value


def _agrees(ev: Row, pins: Row, card: Optional[Row], inp: RetryInputs, workstream: str) -> bool:
    """Do the bindings stored with a decision (its pins, its assessment Card, the Build run it names, the reviews it lists)
    name what its evidence ``ev`` names? One that is gone says nothing, and nothing is compared with what is registered,
    eligible or newest now."""
    scope, build = ev.get("reviewed"), _part(ev, "reviewed", "build_card_id")
    delivered = next((parse_json_dict(r.get("metadata")) for r in inp.runs.get(str(build), ()) if r.get("id") == _part(scope, "build_run_id")), {})
    heads = {str(head).lower() for i in _part(scope, "review_card_ids") or () for r in inp.runs.get(i, ())
             if (head := parse_json_dict(r.get("metadata")).get("head_sha")) is not None}
    builds = [str(b["id"]) for b in unit_builds(inp.tasks, ev.get("unit"))]
    stored = [(("workstream",), workstream), *(((key,), pins.get(key)) for key in ("workstream", "unit", "choice")),
              (("assessment_card_id",), _part(pins, "assessment", "card_id")), (("expected_run_id",), _part(pins, "assessment", "run_id")),
              (("reviewed", "build_card_id"), _part(pins, "build", "card_id")), (("reviewed", "build_run_id"), _part(pins, "build", "run_id")),
              (("reviewed", "build_card_id"), assessed_build_id(card)), (("reviewed", "round"), builds.index(build) + 1 if build in builds else None),
              *((("reviewed", "change", key), delivered.get(key)) for key in ("pr_number", "head_sha"))]
    return (not heads or str(_part(scope, "reviewed_head_sha")).lower() in heads) and all(
        said is None or read is None or said == read for said, read in ((_part(ev, *keys), read) for keys, read in stored))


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


def _recorded_build(row: Row, pins: Optional[Row], card: Optional[Row], inp: RetryInputs, workstream: str) -> tuple[bool, list[str]]:
    """``(is the row one whole decision, the Builds its records name)``: exactly one when it is, from what was stored with it
    and its assessment Card (``None``: gone), never from what is registered or newest now."""
    ev = row["evidence"]
    unit, reviewed = ev.get("unit"), claims_review(ev)
    named = [str(b) for b in (_part(ev, "reviewed", "build_card_id"), _part(pins, "build", "card_id"), assessed_build_id(card)) if b]
    sound = bool(named) and pins != {} and valid_retry_decision(row, unit) and (not reviewed or _change_of(ev["reviewed"]) is not None) \
        and (card is None or assessment_stamps(card.get("body"))[1:] == (ev.get("workstream"), unit))
    return (True, named[:1]) if sound and _agrees(ev, pins or {}, card, inp, workstream) else (False, named)


def _same_change(row: Row, unit: Row) -> Optional[bool]:
    """Was the decision made on the Change of the served ``unit``? ``None``: the row does not say."""
    change = _change_of(row["evidence"].get("reviewed"))
    return None if change is None else bool(change == _shown_change(unit, change))


def _shown_change(unit: Row, like: Any) -> Any:
    """The number, or for a branch name the local branch, of the served ``unit``."""
    return unit["number"] if type(like) is int else str(unit["key"]).removeprefix("local:")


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
        ev, recorded = row["evidence"], inp.pins.get(str(row["id"]))
        sound, named = _recorded_build(row, recorded, tasks.get(str(ev.get("assessment_card_id"))), inp, facts.workstream)
        receipt = _retry_receipt(row, facts.workstream, recorded or {}, facts.host_roots) if sound else None
        if held := {holder[b] for b in named if b in holder}:
            out.update(dict.fromkeys(held, receipt))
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


def _override(row: Optional[Row], special: bool, unit: Row, key: str, facts: WorkstreamFacts, rounds: Sequence[Sequence[Row]]
              ) -> Optional[Receipt]:
    """The receipt of the override ``row`` in force on ``unit`` with the target the row itself records, which may be another
    Workstream's; ``None`` when it is not here, malformed or contradicts the round it covers."""
    ev = row.get("evidence") if row is not None else None
    if row is None or not isinstance(ev, Mapping) or not isinstance(row.get("workstream"), str):
        return None
    review = unit.get("specialist_review") or {}
    given = ev.get("reviewers") if special else ev.get("verify_card_ids")
    ids: Any = [_part(r, "id") for r in given] if special and isinstance(given, list) else given
    change, panel = ev.get("change_id"), None if special else ev.get("panel_id")
    if not _typed_target(change, ev.get("base_branch"), ev.get("head_sha"), ids) or not isinstance(panel, (str, type(None))) \
            or change != _shown_change(unit, change):
        return None
    round_ = review.get("round") or {}
    if special and (ev.get("round_id"), str(ev["head_sha"]).lower(), sorted(ids)) != (
            round_.get("id"), review.get("head_sha"), sorted(review.get("failing_reviewer_ids") or ())):
        return None
    index = round_.get("index") if special else _round_of(set(ids), panel, rounds)
    return _receipt(row, *(("specialist_override", "countersign_specialists") if special else ("review_override", "countersign")),
                    row["workstream"], facts.host_roots, unit=key if row["workstream"] == facts.workstream else None, change_id=change,
                    base_branch=ev.get("base_branch"), head_sha=ev["head_sha"], round=index, review_ids=[*ids, *([panel] if panel else [])])


def _overrides(unit: Row, key: str, facts: WorkstreamFacts, rounds: Sequence[Sequence[Row]], rows: Mapping[str, Row]
               ) -> Optional[list[Receipt]]:
    """The overrides in force on ``unit``; ``None`` when one is and its stored row cannot be served."""
    review = unit.get("specialist_review") or {}
    signed = [(False, unit["countersign_id"])] if unit["countersigned"] else []
    signed += [(True, review["countersign_id"])] if review.get("state") == "countersigned" else []
    out = [_override(rows.get(str(found)), special, unit, key, facts, rounds) for special, found in signed]
    return None if None in out else [receipt for receipt in out if receipt is not None]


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
