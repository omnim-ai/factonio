"""The stored shape of the owner's ``retry_limit_decision`` (pure): which text the owner may record and how a row that
keeps the reason apart from the instructions is told from one that does not.

- **Schema 1** (CLI, agent tool, unpinned dashboard form): one ``why``. Where it directs work, it is also the direction.
- **Schema 2** (a *reviewed* decision): ``why`` is only the owner's reason. ``evidence.instructions`` alone directs work,
  for exactly the choices that take a direction, and ``expected_run_id`` / ``terms_digest`` / ``reviewed`` say what was
  reviewed. A Factonio process that predates it reads no valid decision and starts nothing: it never takes the reason
  for a direction.

A row carrying any schema-2 key is judged as schema 2 only, so a damaged one never falls back to schema 1.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from .vocabulary import contains_holdout_reference, is_host_path_value, is_utf8_text

REVIEWED_SCHEMA = 2
INSTRUCTED_CHOICES: tuple[str, ...] = ("different_approach", "spec_conflict")
OWNER_TEXT_MAX = 4000
PROVENANCE = "owner_reviewed"
_REVIEWED_KEYS = frozenset({"expected_run_id", "terms_digest", "instructions", "provenance", "reviewed"})
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")  # what the public Trail strips: all but tab and newline


def is_terms_digest(value: Any) -> bool:
    return isinstance(value, str) and _DIGEST_RE.fullmatch(value) is not None


def owner_text_failure(name: str, value: Any) -> Optional[str]:
    """Why ``value`` cannot be stored as the owner's ``name`` and shown back unchanged (``None``: it can). The text
    itself is never quoted."""
    if not isinstance(value, str) or not value.strip():
        return f"{name} must be a non-blank string"
    if value != value.strip() or len(value) > OWNER_TEXT_MAX:
        return f"{name} must be trimmed text of at most {OWNER_TEXT_MAX} characters"
    if not is_utf8_text(value) or _CONTROL_RE.search(value):
        return f"{name} may hold no control character but tab and newline"
    if contains_holdout_reference(value) or is_host_path_value(value):
        return f"{name} names a hidden scenario or a host path, which the Decision Trail cannot show back; remove it"
    return None


def instruction_failure(choice: Any, evidence: Mapping[str, Any]) -> Optional[str]:
    """Why ``evidence`` does not hold exactly the ``instructions`` a reviewed ``choice`` takes (``None``: it does)."""
    if choice in INSTRUCTED_CHOICES:
        return owner_text_failure("instructions", evidence.get("instructions"))
    return f"{choice} takes no instructions" if "instructions" in evidence else None


def claims_review(evidence: Mapping[str, Any]) -> bool:
    """Is this row's evidence to be judged as a reviewed decision, sound or not?"""
    return evidence.get("schema") == REVIEWED_SCHEMA or not _REVIEWED_KEYS.isdisjoint(evidence)


def _sound_review(row: Mapping[str, Any], evidence: Mapping[str, Any]) -> bool:
    run_id = evidence.get("expected_run_id")
    return type(evidence.get("schema")) is int and evidence["schema"] == REVIEWED_SCHEMA and "unit" in evidence \
        and type(run_id) is int and run_id > 0 and is_terms_digest(evidence.get("terms_digest")) \
        and evidence.get("provenance") == PROVENANCE and isinstance(evidence.get("reviewed"), Mapping) \
        and row.get("card_id") == evidence.get("assessment_card_id") \
        and owner_text_failure("why", row.get("why")) is None \
        and instruction_failure(evidence.get("choice"), evidence) is None


def sound_schema(row: Mapping[str, Any], evidence: Mapping[str, Any]) -> bool:
    """Does the row hold one whole decision of the schema it claims?"""
    return _sound_review(row, evidence) if claims_review(evidence) else evidence.get("schema") == 1


def reviewed_fields(evidence: Mapping[str, Any]) -> dict[str, Any]:
    """What a sound row's decision adds when it was reviewed: the pinned ``run_id`` and its ``instructions`` (``None``:
    the choice takes none); ``{}`` for schema 1."""
    return {"run_id": evidence["expected_run_id"], "instructions": evidence.get("instructions")} \
        if claims_review(evidence) else {}


def is_reviewed(decision: Optional[Mapping[str, Any]]) -> bool:
    """Does a governing ``decision`` keep its instructions apart from its why?"""
    return decision is not None and "instructions" in decision


def owner_direction(decision: Mapping[str, Any]) -> Any:
    """The one text of ``decision`` that may direct work: a reviewed decision's instructions, never its why."""
    return decision["instructions"] if is_reviewed(decision) else decision.get("why")


def quoted(text: str) -> str:
    """``text`` as a Markdown quote, line for line: no line of it can start a heading, a stamp or a list entry."""
    return "\n".join(f"> {line}".rstrip() for line in text.splitlines())


# --- a decision that does not count -------------------------------------------------------------------------------------

# What follows once the decision on an assessment ended: that Card is never decided twice.
DECIDE_AGAIN = ("archive the assessment Card on the Hermes Kanban board, then request the Build again: that starts a new "
                "assessment to decide on")
ARCHIVED_FIRST = "if its Build Card is archived, keep it archived and have the PM reconcile its delivery first"


def decide_again(archived: Optional[str]) -> str:
    """`DECIDE_AGAIN`, unless the reviewed Build Card was ``archived``: only a done Build is assessed, and a completed one is
    never run again for that."""
    return DECIDE_AGAIN if archived is None else (
        f"keep the archived Build Card {archived} archived (running it again would repeat completed work) and have the PM "
        "reconcile the delivery it already made; only then can an eligible fresh assessment and a new owner decision follow, "
        "and neither starts by itself")


class Ended(NamedTuple):
    """A decision that authorizes nothing: what its evidence did not prove when it was recorded (``missing``) or, with
    nothing missing, that its assessment ran again. ``unit`` and ``build_id``: the Unit and the Build it was made on."""

    decision_id: str
    missing: tuple[str, ...] = ()
    unit: Optional[str] = None
    build_id: Optional[str] = None


def archived_build(ended: Ended, cards: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """The Build ``ended`` was decided on, when that Card is archived now."""
    return next((str(c["id"]) for c in cards if str(c["id"]) == ended.build_id and c["status"] == "archived"), None)


def owner_budget(budget: tuple[bool, str], decision: Any, ended: Mapping[str, Ended], unit: Optional[str],
                 builds: Sequence[Mapping[str, Any]]) -> tuple[bool, str]:
    """The plain ``budget`` of ``unit``, closed while no ``decision`` governs and the owner's newest one on its newest Build
    ``ended``: no budget, not even a raised one, stands in for a new decision."""
    mine = [e for e in ended.values() if e.unit == unit]
    if not (budget[0] and decision is None and mine and builds) or mine[-1].build_id not in (None, str(builds[-1]["id"])):
        return budget
    return False, "the owner's decision on its newest Build does not count, and no budget stands in for a new one"


def decided_before(ended: Optional[Ended], card_id: Any, archived: Optional[str] = None) -> str:
    """Why assessment ``card_id``, whose decision ``ended``, waits for nobody and what starts a new one (``""`` without
    such a decision)."""
    if ended is None:
        return ""
    why = f"assessment Card {card_id} ran again after it" if not ended.missing else \
        f"its evidence was incomplete when it was recorded ({'; '.join(ended.missing)}), which no later repair completes"
    return f"the owner's decision {ended.decision_id} does not count, because {why}, and that Card is decided once; {decide_again(archived)}"


def governing_rows(rows: Sequence[Mapping[str, Any]], pins: Mapping[str, Mapping[str, Any]], newest_run: Callable[[str], Any],
                   gaps: Callable[[Mapping[str, Any]], Sequence[str]]) -> tuple[list[Any], dict[str, Ended]]:
    """``(the ``retry_limit_decision`` rows that may still authorize work, {assessment Card: the decision on it that does
    not})``. ``pins``: the evidence each was recorded on, by decision id; a row without (recorded before there were any)
    keeps its earlier rules. One whose evidence has ``gaps`` never authorizes anything. A schema-1 one stops once its Card
    ran again since the run it was recorded on, which ``newest_run`` of that Card tells. A reviewed row (schema 2) names its
    own run, so a later one never replaces what it is read from. The newest row of a Unit alone governs: one that ended leaves
    no older grant in force."""
    kept, ended = [], dict[str, Ended]()
    for row in rows:
        on, evidence = pins.get(str(row["id"])), row["evidence"]
        missing, unit = () if on is None else tuple(gaps(on)), evidence.get("unit")
        if on is None or not missing and (evidence.get("schema") != 1
                                          or on["assessment"]["run_id"] == newest_run(on["assessment"]["card_id"])):
            kept.append(row)
        else:
            kept = [r for r in kept if r["evidence"].get("unit") != unit]
            ended[str(evidence.get("assessment_card_id"))] = Ended(
                str(row["id"]), missing, unit, ((on or {}).get("build") or {}).get("card_id"))
    return kept, ended
