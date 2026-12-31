"""Bind the Behavior Check's assigned bytes to its Card and verify its receipt."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any, Optional

from ..foundation.vocabulary import BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY
from .panel_parts.stamps import BEHAVIOR_TASK_KEYS, CODE_TASK_KEYS, panel_roster

ASSIGNMENT_KEY = "behavior_assignment"
ASSIGNMENT_SCHEMA_VERSION = 1
ACCEPTANCE_DOCUMENT, REQUEST = "acceptance_document", "request"
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_CARD_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_BEHAVIOR_CARD_KEYS = (*BEHAVIOR_TASK_KEYS, "behavior_card_id", "blackbox_card_id")
_ROUND_KEYS = frozenset({*CODE_TASK_KEYS, *_BEHAVIOR_CARD_KEYS, "panel_lanes", "blackbox_mode", "acceptance_contract",
                         "acceptance_path", ASSIGNMENT_KEY})


def _behavior_cards(evidence: Mapping[str, Any]) -> list[Any]:
    """Every Behavior Check Card id a ``spawn_verify`` row records, canonical or legacy, a Panel's lanes included."""
    lanes = evidence.get("panel_lanes")
    rows = [evidence, *(lane for lane in lanes if isinstance(lane, Mapping))] if isinstance(lanes, list) else [evidence]
    return [row[k] for row in rows for k in _BEHAVIOR_CARD_KEYS if row.get(k) is not None]


def _mechanical_only(evidence: Mapping[str, Any]) -> bool:
    return evidence.get("blackbox_mode") in BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY


def _recorded_assignment(evidence: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The assignment ``evidence`` records, ``None`` unless it is exactly what `assignment_evidence` makes and the rest
    of the row agrees with it."""
    found = evidence.get(ASSIGNMENT_KEY)
    if not isinstance(found, Mapping):
        return None
    card, source, sha256 = found.get("card_id"), found.get("source"), found.get("sha256")
    cards = _behavior_cards(evidence)
    if not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256) or type(found.get("schema_version")) is not int \
            or source not in (ACCEPTANCE_DOCUMENT, REQUEST) or not isinstance(card, str) or not _CARD_ID_RE.fullmatch(card):
        return None
    whole = {"schema_version": ASSIGNMENT_SCHEMA_VERSION, "role": "behavior", "card_id": card, "source": source,
             "sha256": sha256, "version": f"sha256:{sha256}"}
    panel = evidence.get("panel_lanes") is not None or evidence.get("rigor") == "high"
    agrees = bool(cards) and all(c == card for c in cards) and card not in [evidence.get(k) for k in CODE_TASK_KEYS] \
        and not (panel and panel_roster(evidence).problem) and not _mechanical_only(evidence) \
        and (evidence.get("acceptance_contract") is True) == (source == ACCEPTANCE_DOCUMENT)
    return whole if agrees and dict(found) == whole else None


def assignment_evidence(evidence: Mapping[str, Any], source: Optional[str], sha256: Optional[str]) -> dict[str, Any]:
    """The receipt fields binding the contract to the Behavior Check Card the round's ``evidence`` names; ``{}`` for a
    round without one. ``ValueError`` when the two do not match, so no such receipt is recorded."""
    cards = _behavior_cards(evidence)
    if source is None and not cards:
        return {}
    fields = {ASSIGNMENT_KEY: {"schema_version": ASSIGNMENT_SCHEMA_VERSION, "role": "behavior",
                               "card_id": cards[0] if cards else None, "source": source, "sha256": sha256,
                               "version": f"sha256:{sha256}"},
              **({"acceptance_contract": True} if source == ACCEPTANCE_DOCUMENT else {})}
    if _recorded_assignment({**evidence, **fields}) is None:
        raise ValueError("the round's Behavior Check and its assigned Acceptance Contract do not match")
    return fields


def assignment_history(evidence: Mapping[str, Any], intact: Callable[[str], bool]) -> Optional[dict[str, Any]]:
    """What a ``spawn_verify`` row proves about its Behavior Check's contract, as a read serves it: ``state`` ``assigned``
    (valid, and ``intact(sha256)`` observed that version's bytes), ``unavailable``, ``version_not_recorded`` (a round from
    before versions) or ``not_applicable`` (recorded as having no Behavior Check). Only a valid assignment's own fields
    are repeated. ``None``: the row records no lane at all, so nothing says it had a Behavior Check."""
    if not _ROUND_KEYS & evidence.keys():
        return None
    if ASSIGNMENT_KEY not in evidence:
        earned_away = _mechanical_only(evidence) and not _behavior_cards(evidence)
        return {"state": "not_applicable" if earned_away else "version_not_recorded"}
    found = _recorded_assignment(evidence)
    if found is None:
        return {"state": "unavailable"}
    return {**found, "state": "assigned" if intact(found["sha256"]) else "unavailable"}
