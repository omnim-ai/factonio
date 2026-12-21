"""The owner's dismissal of one current rejected round (#639 Unit 2): its round identity and served actions. Pure.

A current, actionable ``review_rejection`` / ``specialist_rejection`` (Unit 1 eligibility: no Build retry runs and no
newer round superseded it) serves ``Don't accept this round`` beside its Countersign; once the owner dismissed that
exact round its Countersign is disabled with `DISMISSED_REASON` (the item moves to Being handled) and ``Undo
dismissal`` is served instead. The round key digests what identifies the exact round, so a new rejected round (even
at the same head) is never dismissed and unrelated activity never rotates it. It binds the exact attempt and Verdict of
every Card governing the rejection: the Build heading its round, the failing Verify Cards and every lane of a failing
panel, or every required or failing rostered specialist Card (whichever Workstream rostered it; an advisory reviewer's
progress never governs a required rejection). A round whose governing attempt cannot be read serves no dismiss or
undo and no recorded dismissal applies to it: it stays actionable (a request on it is unavailable, `unreadable`). A
dismissal grants nothing: it is not an input of any verdict, countersign, Merge Gate or retry.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Mapping, Sequence
from typing import Any, Optional

from ..metrics.workstream_summary import change_lifecycle, norm_phase, unit_rounds
from . import actions
from .served import served_text
from .workstream_units import WorkstreamFacts

DISMISSED_REASON = "You did not accept this round; it still blocks landing. Undo the dismissal to decide again"


def round_key(workstream: str, kind: str, unit_key: str, logical: Optional[Sequence[str]],
              evidence: Mapping[str, Any]) -> str:
    """The opaque, stable key of one exact rejected round: its Workstream, item kind, delivery group (``unit_key``),
    logical Unit (``logical``: its trusted ``(Unit stamp, registered slug)``, ``None`` for an implicit Unit) and
    round ``evidence`` (Change, head, failing set and the attempts or roster round that produced it)."""
    text = json.dumps([workstream, kind, unit_key, logical, evidence], sort_keys=True, default=str)
    return f"rk_{hashlib.sha256(text.encode('utf-8')).hexdigest()[:32]}"


def item_of(facts: WorkstreamFacts, kind: str, unit: Mapping[str, Any]) -> str:
    """The id of the inbox item of ``kind`` `inbox.unit_items` serves for ``unit`` (Workstream, served Unit key)."""
    return actions.item_id(kind, (facts.workstream, served_text(str(unit["key"]), roots=facts.host_roots) or "unit"))


def dismissal(facts: WorkstreamFacts, kind: str, unit: Mapping[str, Any], evidence: Optional[Mapping[str, Any]],
              logical: Optional[Sequence[str]]) -> tuple[Optional[str], list[dict[str, Any]]]:
    """``(countersign disabled reason, [dismiss or undo action])`` of a current rejection of ``kind`` on ``unit``
    (logical Unit ``logical``: `workstream_actions.Retirements.units`) of an open Workstream (``meta.closed``, as the
    summary resolves it) whose Change is confirmed open (`change_lifecycle`) and whose exact round ``evidence`` is
    complete (else ``(None, [])``: a Done Workstream's items and a merged, closed or unconfirmed Change need no
    decision, and a round it cannot bind is never dismissed, so it stays actionable and no recorded dismissal applies
    to it): `DISMISSED_REASON` and ``undo`` once the owner dismissed this exact round, else ``None`` and ``dismiss``.
    The action targets the very inbox item `inbox.unit_items` serves (same kind, Workstream and served Unit key)."""
    if evidence is None or facts.meta.get("closed") is True \
            or change_lifecycle(unit, facts.meta.get("change_gates")) != "open":
        return None, []
    key = round_key(facts.workstream, kind, str(unit["key"]), logical, evidence)
    state = facts.dismissal(key)
    act = actions.rejection_dismissal_action(item_id=item_of(facts, kind, unit), workstream=facts.workstream,
                                             round_key=key, operation="undo" if state.dismissed else "dismiss",
                                             version=state.version)
    return (DISMISSED_REASON if state.dismissed else None), [act]


ATTEMPTS = "_card_attempts"  # private specialist review key, never served: rostered Card id -> its `card_attempt`


def card_attempt(runs: Sequence[Mapping[str, Any]]) -> Optional[list[Any]]:
    """One Card's exact settled attempt from its kanban ``runs`` (oldest first): their count and the newest run's id,
    start and end, so a re-execution of the same Card always yields a new value; ``None`` without a run."""
    if not runs:
        return None
    return [len(runs), *(runs[-1].get(k) for k in ("id", "started_at", "ended_at"))]


def attempt(facts: WorkstreamFacts, card_id: Any) -> Optional[list[Any]]:
    """The exact settled attempt of one Card of this Workstream: its run count and its current attempt's
    ``(started_ms, ended_ms)``, so a re-execution of the same Card always yields a new value. ``None`` for a Card
    outside ``facts.cards`` or without an id: its attempt is unreadable here, so no round it governs can be bound."""
    cid = None if card_id is None else str(card_id)
    if cid is None or cid not in facts.card_ids:
        return None
    return [len(facts.runs.get(cid) or ()), *(facts.attempts.get(cid) or (None, None))]


def build_attempts(facts: WorkstreamFacts, unit: Mapping[str, Any], governing: Optional[Collection[str]] = None
                   ) -> Optional[list[list[Any]]]:
    """``[[Build id, *attempt]]`` of each Build heading a round of ``unit`` (`unit_rounds`: parent links, else creation
    order) that holds a ``governing`` Card, or of its latest round when ``governing`` is ``None`` (a specialist review
    governs the Unit's current Change): a re-run of that Build at the same target and head is a new round, while a
    Build of another round, Unit or Workstream never rotates it. ``[]`` for a round without a Build; ``None`` when a
    governing Build's attempt (`attempt`) is unreadable."""
    rounds = unit_rounds(list(unit.get("cards") or ()))
    held = rounds[-1:] if governing is None else \
        [r for r in rounds if any(str(c.get("id")) in governing for c in r)]
    builds = sorted({str(r[0].get("id")) for r in held if r and norm_phase(r[0]) == "build"})
    found = [attempt(facts, b) for b in builds]
    return None if None in found else [[b, *a] for b, a in zip(builds, found, strict=True) if a is not None]


def review_evidence(target: Mapping[str, Any], facts: WorkstreamFacts, unit: Mapping[str, Any]
                    ) -> Optional[dict[str, Any]]:
    """The round evidence of a ``review_rejection``: its countersign target (Change, head, failing Verify Cards,
    panel), the id, Verdict and exact attempt (`attempt`) of each governing Card (the failing Cards, then every lane
    of the failing panel: the target pins the panel by id only) and of the Builds whose rounds hold them
    (`build_attempts`). ``None`` when any of it is missing (no failing Card or panel lane, no Change or head, or a
    governing Card or Build whose attempt is unreadable)."""
    ids = sorted(str(c) for c in target.get("verify_card_ids") or ())
    panel = target.get("panel_id")
    cards = unit.get("cards") or ()
    lanes = sorted(str(c.get("id")) for c in cards if panel is not None and c.get("panel_id") == panel)
    verdicts = {str(c.get("id")): c.get("verdict") for c in cards}
    governing = [*ids, *lanes]
    attempts = [attempt(facts, c) for c in governing]
    builds = build_attempts(facts, unit, set(governing))
    if not governing or (panel is not None and not lanes) or None in attempts or builds is None \
            or target.get("change_id") is None or not target.get("head_sha"):
        return None
    return {"repo": str(target.get("repo") or "").lower(), "change_id": target.get("change_id"),
            "head_sha": target.get("head_sha"), "verify_card_ids": ids, "panel_id": panel, "builds": builds,
            "attempts": [[c, verdicts.get(c), *a] for c, a in zip(governing, attempts, strict=True) if a is not None]}


UNREADABLE = "unreadable"  # `ATTEMPTS` of a review whose rostered Cards' runs could not be read


def unreadable(review: Optional[Mapping[str, Any]]) -> bool:
    """Whether the specialist ``review``'s governing attempts could not be read (`ATTEMPTS` is `UNREADABLE`): no
    dismissal is served or applied, and a request on it is refused as unavailable state, never as ineligible."""
    return isinstance(review, Mapping) and review.get(ATTEMPTS) == UNREADABLE


def specialist_evidence(pins: Mapping[str, Any], review: Mapping[str, Any], builds: Optional[list[list[Any]]]
                        ) -> Optional[dict[str, Any]]:
    """The round evidence of a ``specialist_rejection``: its countersign pins (Change, head, base, failing reviewers,
    required revision), its roster round, the governing Builds (``builds``, `build_attempts`) and each governing
    reviewer's Card, head, brief, state, Verdict and the exact attempt its rostered Card had in the review's read
    (`ATTEMPTS`, any Workstream's Card): every required reviewer and every failing one. An advisory reviewer that
    does not fail (pending, passing, finishing or newly added) never governs it, so its progress keeps the key,
    while re-executing a governing Card at the same head is a new round. ``None`` when any of it is missing (no
    roster round, a failing reviewer without its row, a governing Card whose attempt was not read, a failing one
    without a run, or an unreadable Build)."""
    failing = set(pins.get("specialist_reviewer_ids") or ())
    found, read = review.get("round"), review.get(ATTEMPTS)
    round_: Mapping[str, Any] = found if isinstance(found, Mapping) else {}
    attempts: Mapping[str, Any] = read if isinstance(read, Mapping) else {}
    rows = [r for r in review.get("reviewers") or () if r.get("role") == "required" or r.get("id") in failing]
    cards = [str(r["card_id"]) for r in rows if r.get("card_id")]
    failed = [r for r in rows if r.get("id") in failing]
    if not failing or len(failed) != len(failing) or builds is None \
            or any(c not in attempts for c in cards) or any(not r.get("card_id") for r in failed) \
            or any(attempts[str(r["card_id"])] is None for r in failed) or round_.get("id") is None \
            or pins.get("change_id") is None or not pins.get("expected_head_sha"):
        return None
    return {**{k: pins.get(k) for k in ("repo", "change_id", "expected_head_sha", "base_branch", "policy_revision")},
            "repo": str(pins.get("repo") or "").lower(), "specialist_reviewer_ids": sorted(failing),
            "round": [round_.get(k) for k in ("id", "index", "head_sha", "policy_revision")], "builds": builds,
            "reviewers": sorted([[str(r.get("id")), r.get("role"), r.get("card_id"), r.get("head_sha"),
                                  r.get("brief_sha256"), r.get("state"), r.get("verdict"),
                                  attempts.get(str(r["card_id"])) if r.get("card_id") else None] for r in rows],
                                key=str)}
