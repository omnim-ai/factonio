"""The registry of Decision Request kinds (Pure Core): what each kind asks about, where its obligation comes from, its
typed effect choices with their confirmation and permitted steps, its required evidence, refusal and recovery.

`registered` admits a kind only with its whole contract (`contract_gaps`), so an incomplete registration fails at
import instead of serving a question nobody can validate, confirm, refuse or recover.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

MAX_TEXT = 2000
CONFIRMATIONS: tuple[str, ...] = ("single", "hold")  # one activation, or the one-second hold (with typed fallback)


@dataclass(frozen=True)
class Input:
    name: str
    label: str
    required: bool = True
    max_chars: int = MAX_TEXT


@dataclass(frozen=True)
class Choice:
    id: str
    label: str
    consequence: str
    confirmation: str
    inputs: tuple[Input, ...] = ()
    steps: tuple[str, ...] = ()  # the only effect steps a receipt of this choice may claim (none for a disposition)


@dataclass(frozen=True)
class Kind:
    """One registered request kind. ``source`` names the production record that opens it; a kind whose stage has no
    such record yet says so there and is never opened."""

    name: str
    levels: tuple[str, ...]
    source: str
    effects: tuple[Choice, ...]
    evidence: tuple[str, ...]
    refusal: str
    recovery: str
    optional: tuple[str, ...] = ()  # subject levels named only when the obligation has them (a Card outside every Unit)
    revision: bool = False  # Request changes is served (it authorizes only the corresponding revision)


def _choice_gaps(choice: Choice) -> list[str]:
    gaps = [] if choice.id and choice.label and choice.consequence else ["validation: a choice needs id, label, consequence"]
    if choice.confirmation not in CONFIRMATIONS:
        gaps.append(f"confirmation: {choice.id} declares none")
    if not choice.steps:
        gaps.append(f"validation: {choice.id} names no permitted step")
    if any(not i.name or not i.label or not 0 < i.max_chars <= MAX_TEXT for i in choice.inputs):
        gaps.append(f"validation: {choice.id} has an untyped or unbounded input")
    return gaps


def contract_gaps(kind: Kind) -> list[str]:
    """What ``kind`` lacks of the registration contract (empty: complete)."""
    gaps = [g for c in kind.effects for g in _choice_gaps(c)]
    if not kind.levels or not kind.effects or len({c.id for c in kind.effects}) != len(kind.effects):
        gaps.append("validation: a kind needs subject levels and distinct effect choices")
    gaps += [f"{name}: missing" for name in ("evidence", "refusal", "recovery", "source") if not getattr(kind, name)]
    return gaps


def registered(*kinds: Kind) -> dict[str, Kind]:
    """``kinds`` by name; ``ValueError`` naming every gap of an incomplete or duplicate registration."""
    gaps = [f"{k.name}: {g}" for k in kinds for g in contract_gaps(k)]
    if len({k.name for k in kinds}) != len(kinds):
        gaps.append("duplicate kind names")
    if gaps:
        raise ValueError("incomplete decision request registration: " + "; ".join(gaps))
    return {k.name: k for k in kinds}


_FEEDBACK = (Input("feedback", "What needs to change"),)
_REASON = (Input("reason", "Reason"),)
_LATER = "Enabled by a later Decision Requests Unit; nothing can be authorized here yet."
_RECOVERY = "Resume work retries only the missing continuation of the recorded choice; it never repeats an effect."

KINDS: dict[str, Kind] = registered(
    Kind("blocker_answer", ("workstream", "card"), "the structured question bound to a Card's current block",
         (Choice("answer", "Answer", "Sends your answer to this blocked run only.", "single",
                 (Input("answer", "Answer"),), ("answer",)),),
         ("block",), _LATER, _RECOVERY, optional=("unit",)),
    Kind("plan_review", ("workstream", "stage"), "none yet: no Plan stage record waits for the owner before Unit 4",
         (Choice("approve", "Approve Plan", "Approves only this Plan revision and releases its next stage.", "single",
                 steps=("approve",)),),
         ("plan",), _LATER, _RECOVERY, revision=True),
    Kind("design_review", ("workstream", "stage", "card"), "a finished Design Card without an owner decision",
         (Choice("approve", "Approve Design", "Approves only this Design revision and releases eligible work.", "single",
                 steps=("approve",)),),
         ("design", "previews"), _LATER, _RECOVERY, optional=("unit",), revision=True),
    Kind("retry_limit", ("workstream", "unit"), "a finished assessment of a Unit at its Retry limit",
         tuple(Choice(c, label, effect, "single", steps=("record",)) for c, label, effect in (
             ("complete_fix", "Allow one complete fix", "Permits exactly one more Build attempt."),
             ("different_approach", "Change approach", "Requires the matching amendment before any Build."),
             ("spec_conflict", "Change the promise", "Requires the matching amendment before any Build."),
             ("verification_problem", "Fix verification", "Repairs verification only; grants no Build."))),
         ("assessment",), _LATER, _RECOVERY),
    Kind("countersign", ("workstream", "unit"), "a Unit's current rejected or inconclusive review round",
         (Choice("countersign", "Countersign", "Accepts exactly the shown findings for this round.", "hold", _REASON,
                 ("countersign",)),),
         ("findings",), _LATER, _RECOVERY),
    Kind("harness_grant", ("repository",), "a live Harness digest without a grant",
         (Choice("approve", "Approve Harness", "Grants exactly the shown command digest.", "hold", steps=("grant",)),),
         ("grant",), _LATER, _RECOVERY),
    Kind("publish", ("workstream", "unit"), "a verified local branch under publish policy ask",
         (Choice("publish", "Publish", "Pushes the shown branch and opens the shown Change.", "hold",
                 steps=("push", "open")),),
         ("change",), _LATER, _RECOVERY),
    Kind("land", ("workstream", "unit"), "a verified Change with a ready Merge Gate under merge policy ask",
         (Choice("land", "Land", "Lands the shown Change by the shown method if every gate passes.", "hold",
                 steps=("land",)),),
         ("change", "gates"), _LATER, _RECOVERY),
)

DISPOSITIONS: Mapping[str, Choice] = {c.id: c for c in (
    Choice("defer", "Decide later", "Keeps this question visible, counted once and blocked, without alerts. "
           "Nothing is authorized.", "single"),
    Choice("revisit", "Revisit", "Brings this question back for review without a new alert. Nothing is authorized.",
           "single"),
    Choice("decline", "Decline", "Records a no for these terms. The gate stays closed; nothing is authorized.",
           "single"),
    Choice("request_changes", "Request changes", "Sends your feedback for a revision. This is not an approval.",
           "single", _FEEDBACK),
    Choice("dismiss", "Dismiss", "Retires this notice only. Any outstanding obligation stays open; nothing is "
           "authorized.", "single"),
)}
