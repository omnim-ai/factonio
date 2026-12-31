"""Project merge-only questions. Plan and Design use the common ledger overlay."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..verification.merge_only import CHOICES as LIMIT_EFFECTS
from ..verification.merge_only import REASONS, limit_pins, repo_name
from . import actions
from .workstream_units import epoch_ms

_LIMIT_LABELS = {"grant": "Grant one more", "decline": "Decline"}


class GateInputs(NamedTuple):
    questions: Sequence[Mapping[str, Any]]


def _unit_words(unit: Optional[str]) -> str:
    return "its implicit Unit" if unit is None else f"Unit {unit}"


def limit_gate(question: Mapping[str, Any], unit_key: Optional[str]) -> dict[str, Any]:
    terms, choices = question["evidence"]["terms"], tuple(LIMIT_EFFECTS)
    pins = {choice: limit_pins(question, choice) for choice in choices}
    one = pins[choices[0]]
    repo = repo_name(terms["change"])
    change = f"{repo}#{one['change_id']}"
    where = (f"Request {one['request_id']}: Change {change}, Workstream {one['workstream']}, {_unit_words(one['unit'])}, "
             f"continues Build {one['source_card_id']}. Head {one['head_sha']}, target base {one['base_sha']}. "
             f"{one['count_used']} merge-only Builds so far; the cap is {one['cap']}. Reason: {REASONS[terms['reason']]}.")
    return {"request_id": one["request_id"], "repo": repo, "card_id": one["source_card_id"],
            "created_ms": epoch_ms(question.get("ts")), "unit_key": unit_key,
            "title": f"One more merge-only Build for #{one['change_id']}?", "context": where,
            "actions": [actions.merge_only_limit_action(pins=pins[choice], label=_LIMIT_LABELS[choice],
                                                        consequence=f"{LIMIT_EFFECTS[choice]} {where}")
                        for choice in choices]}


def project(inputs: Optional[GateInputs], unit_of: Mapping[str, Optional[str]], replies: Collection[str],
            settled: Collection[str], created_ms: Mapping[str, Optional[int]],
            roots: Sequence[str] = ()) -> dict[str, Any]:
    return {"limits": [limit_gate(q, unit_of.get(str(q["evidence"]["terms"]["source_card_id"]))) for q in inputs.questions
                       if q["evidence"]["terms"]["source_card_id"] not in settled] if inputs else []}


def actions_of(gates: Mapping[str, Any], unit_of: Mapping[str, Optional[str]], unit_key: Optional[str]
               ) -> list[dict[str, Any]]:
    return [a for limit in gates["limits"] if limit["unit_key"] == unit_key for a in limit["actions"]]
