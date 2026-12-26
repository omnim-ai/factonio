"""What follows a recorded Retry-limit decision (Pure Core, zero I/O).

- **Wake**: which one keyed session the decision may wake (`wake_session_key`) and the continuation request it is sent
  (`wake_notice`), read by the Thin Shell `orchestrator.retry_wake`. A wake is a courtesy, never proof of work.
- **Continuation**: the one first action the decision owes, read by `orchestrator.retry_continuation`. Its pins are the
  evidence the owner decided on. `continuation_step` settles an action that already exists, whoever started it, before it
  looks at anything else; pins that are incomplete (`pin_gaps`) or no longer true (`pin_changes`) authorize nothing.
  `schedule` bounds rechecks: a policy hold is rechecked on a fixed cadence, a transient failure backs off and is
  escalated to the PM after `ESCALATE_AFTER` attempts, and everything else is final.
"""

from __future__ import annotations

import re
from typing import Any, Mapping, NamedTuple, Optional, Sequence

from .panel import classify_phase_from_card
from .retry_assessment import (
    amendment_binding_failures, parse_amendment_stamp, parse_retry_decision_stamp,
)
from .review_correction import assessment_stamps, header_stamp
from .rounds import board_order

# What the woken session resumes under each choice: only the recorded action, never a second policy.
RESUME: dict[str, str] = {
    "complete_fix": "request the one Build this decision allows (`factonio_spawn_build`) once, unless it already exists",
    "different_approach": "arrange the amendment Card stamped `- Amendment for decision:` with it; no Build before that "
                          "Card is done",
    "spec_conflict": "arrange the Define amendment Card stamped `- Amendment for decision:` with it; no Build before "
                     "that Card is done",
    "verification_problem": "fix verification; no Build follows this decision",
}
# A `different_approach` / `spec_conflict` whose `retry_assessment.decision_effect` is ``directed_build``.
RESUME_DIRECTED = ("request the next Build this decision directs (`factonio_spawn_build`) once, unless it already "
                   "exists; it carries the owner's direction and needs no amendment")


def wake_session_key(session_id: Any, subs: Sequence[Any], profile: Optional[str]) -> Optional[str]:
    """The one keyed Desktop / TUI session that drives an assessment Card, else ``None``: the Card's stamped creator
    ``session_id`` with exactly one TUI subscription on the Card, for that session, in ``profile`` and on no thread.
    A messaging chat id is no session key, and any other or ambiguous subscriber wakes nobody."""
    key = session_id.strip() if isinstance(session_id, str) else ""
    tui = [s for s in subs if isinstance(s, Mapping) and s.get("platform") == "tui"]
    if not key or len(tui) != 1 or not profile:
        return None
    sub = tui[0]
    return key if sub.get("chat_id") == key and sub.get("notifier_profile") == profile and not sub.get("thread_id") \
        else None


def wake_notice(row: Mapping[str, Any]) -> str:
    """The continuation request of a recorded decision ``row`` (`record_retry_decision`'s result): safe identity, the
    decision id, choice and effect only, never worker prose or client routing."""
    resume = RESUME_DIRECTED if row.get("effect") == "directed_build" else RESUME[row["choice"]]
    unit = f", Unit `{row['unit']}`" if row.get("unit") else ""
    return (f"[Factonio] The owner recorded Retry-limit decision `{row['decision_id']}` ({row['choice']}) on assessment "
            f"Card `{row['assessment_card_id']}` of Workstream `{row['workstream']}`{unit}. Check that decision and the "
            f"work already started, respect pause and every other gate, then resume only the recorded action: "
            f"{resume}.")


# --- The first action a decision owes -----------------------------------------------------------------------------------

HOLD_RECHECK_S = 60.0
RETRY_BASE_S = 30.0
ESCALATE_AFTER = 5
ESCALATED_RECHECK_S = 3600.0
ROUTE_FAILED, ROUTE_RETRYING, ROUTE_ESCALATED = "failed", "route_retrying", "route_escalated"
ROUTE_OWED = (ROUTE_RETRYING, ROUTE_ESCALATED)
TARGET_S = 120.0  # the owner's target from the recorded decision to its first authorized step or evidenced hold
PM = "the PM (orchestrator)"
OWNER = "the owner"
# The action of each `retry_assessment.EFFECTS` entry; a verification problem never has a Card, so never a Build.
FIRST_ACTION: dict[str, str] = {"one_build": "build", "directed_build": "build", "amendment": "amendment", "none": "handoff"}
_ACTION_PHASE: dict[str, str] = {"one_build": "build", "directed_build": "build", "amendment": "define"}
MANUAL_ACTION = "manual_action"
AMENDMENT_REASON: dict[str, str] = {"different_approach": "approach", "spec_conflict": "spec_conflict"}
_PINNED: dict[str, str] = {
    "board": "the board was moved or replaced", "origin": "the Workstream's start record changed",
    "repo": "the Repository's registration changed", "mode": "the Workstream's mode changed",
    "effect": "the choice has another effect now", "assessment": "the assessment was re-run, edited or replaced",
    "build": "a newer Build or Build run exists", "target": "the reviewed delivery changed",
    "route": "the target base or stack changed", "integration": "the integration branch changed",
    "round": "a newer Verify round exists", "evidence": "the review evidence changed", "spec": "spec.md changed",
}
_REQUIRED = tuple(name for name in _PINNED if name != "integration") + ("workstream", "choice")
_CONTINUATION_LABEL = "- Retry continuation:"
_CONTINUATION_RE = re.compile(rf"^{_CONTINUATION_LABEL} `((?:automatic|manual)` of `[^`\n]+)`[ \t]*$", re.MULTILINE)
# The Trail ``result`` of each disposition: what waits for the PM reads as an open escalation.
RESULTS: dict[str, str] = {
    "queued": "spawned", "held": "held", "handoff": "needs_input", "stale": "refused", "unproven": "needs_input",
    "conflict": "conflict", "retrying": "retrying", "escalated": "escalated",
}


class Outcome(NamedTuple):
    """What one check found: a `RESULTS` disposition, a stable reason code and its text, who acts next, what releases or
    settles it, the Card it is about and, for a handoff, the repair the checked assessment asks for."""

    disposition: str
    reason: str
    detail: str
    responsible: str = PM
    release: str = ""
    card_id: Optional[str] = None
    repair: Any = None

    @property
    def key(self) -> str:
        """Its identity: the same key again is no transition."""
        return ":".join((self.disposition, self.reason, self.card_id or "-"))


def outcome_card(key: str) -> Optional[str]:
    """The Card an `Outcome.key` is about."""
    card = key.rpartition(":")[2]
    return None if card in ("", "-") else card


def target_label(repo: str, target: Mapping[str, Any]) -> str:
    """``owner/repo#7@<head>`` or ``<branch>@<head>``."""
    where = target["branch"] if target.get("pr_number") is None else f"{repo}#{target['pr_number']}"
    return f"{where}@{target['head_sha']}"


def continuation_stamp_line(origin: str, label: str) -> str:
    """The header line of a first action: who started it and the reviewed delivery it continues; ``ValueError`` unless
    it parses back."""
    line = f"{_CONTINUATION_LABEL} `{origin}` of `{label}`\n"
    if parse_continuation_stamp(line) != (origin, label):
        raise ValueError("the Retry continuation stamp does not parse back")
    return line


def parse_continuation_stamp(body: Any) -> Optional[tuple[str, str]]:
    """``(origin, reviewed delivery)`` of a Card's one ``- Retry continuation:`` header line, else ``None``."""
    found = header_stamp(_CONTINUATION_RE, body)
    if found is None:
        return None
    origin, _, label = found.partition("` of `")
    return origin, label


def pin_gaps(pins: Mapping[str, Any]) -> list[str]:
    """What the recorded evidence does not prove, so nothing may start from it by itself."""
    return [*map(str, pins.get("gaps") or ()), *(f"no recorded {name}" for name in _REQUIRED if not pins.get(name))]


def reviewed_gaps(pins: Mapping[str, Any], reviewed: Optional[Mapping[str, Any]]) -> list[str]:
    """Which of the terms the owner confirmed (``evidence.reviewed`` of a reviewed decision, ``None``: another one) the
    evidence read for it contradicts. A base the review showed as not settled contradicts nothing."""
    if reviewed is None:
        return []
    change, target, build = reviewed["change"], pins.get("target") or {}, pins.get("build") or {}
    where = "branch" if change["pr_number"] is None else "pr_number"
    pairs = {
        "effect": (reviewed["effect"], pins.get("effect")), "mode": (reviewed["mode"], pins.get("mode")),
        "Build": ((reviewed["build_card_id"], reviewed["build_run_id"]), (build.get("card_id"), build.get("run_id"))),
        "delivery": ((change["pr_number"], change[where], reviewed["reviewed_head_sha"]),
                     (target.get("pr_number"), target.get(where), target.get("head_sha"))),
        "base": (change["base_branch"], change["base_branch"] and target.get("base_branch"))}
    return [f"the {name} is not the one the owner reviewed" for name, (said, read) in pairs.items() if said != read]


def pin_changes(pins: Mapping[str, Any], live: Mapping[str, Any]) -> list[str]:
    """Which pinned facts are no longer true, as text; a fact that cannot be proven now has changed."""
    return [text for name, text in _PINNED.items() if pins.get(name) != live.get(name)]


def _binds(card: Mapping[str, Any], pins: Mapping[str, Any], decision_id: str) -> bool:
    unit, body = pins.get("unit"), card.get("body")
    stamp = parse_continuation_stamp(body)
    if stamp is None or stamp[1] != target_label(pins["repo"]["repo"], pins["target"]) \
            or assessment_stamps(body) != (pins["repo"]["repo"], pins["workstream"], unit):
        return False
    if FIRST_ACTION[pins["effect"]] == "build":
        return classify_phase_from_card(card) == "build" and parse_retry_decision_stamp(body) == decision_id
    return FIRST_ACTION[pins["effect"]] == "amendment" and pins["choice"] in AMENDMENT_REASON and not amendment_binding_failures(
        card, workstream=pins["workstream"], unit=unit, reason=AMENDMENT_REASON[pins["choice"]], decision_id=decision_id)


def first_action_card(cards: Sequence[Mapping[str, Any]], decision_id: str) -> Optional[Mapping[str, Any]]:
    """The oldest of ``cards`` (every status and assignee) stamped with the decision, else ``None``."""
    stamped = board_order([c for c in cards if decision_id in (
        parse_retry_decision_stamp(c.get("body")), parse_amendment_stamp(c.get("body")))])
    return stamped[0] if stamped else None


def existing_action(cards: Sequence[Mapping[str, Any]], pins: Mapping[str, Any], decision_id: str,
                    recorded_cards: Sequence[str]) -> Optional[Outcome]:
    """The outcome a Card already created under the decision settles (``None``: there is none). ``recorded_cards`` are
    the Cards the Trail says were created for it: one the board no longer has is no permission to repeat it. Incomplete
    ``pins`` start nothing automatically, so their action was requested by hand."""
    card = first_action_card(cards, decision_id)
    if card is not None and pin_gaps(pins) and classify_phase_from_card(card) == _ACTION_PHASE.get(str(pins.get("effect"))):
        return Outcome("queued", MANUAL_ACTION, "the action this decision allows was started by hand", "the Kanban dispatcher",
                       "follow the linked Card", str(card["id"]))
    if card is not None and not pin_gaps(pins) and _binds(card, pins, decision_id):
        return Outcome("queued", "first_action", "the first action this decision allows exists", "the Kanban dispatcher",
                       "follow the linked Card", str(card["id"]))
    if card is not None:
        return Outcome("conflict", "other_action", "a Card created under this decision does not continue the reviewed "
                       "delivery it was decided on; nothing else starts", release="settle that Card by hand",
                       card_id=str(card["id"]))
    if recorded_cards:
        return Outcome("conflict", "card_missing", "the Decision Trail records a Card for this decision that the board "
                       "no longer has; it is not created again", release="settle this decision by hand",
                       card_id=str(recorded_cards[0]))
    return None


def continuation_step(pins: Mapping[str, Any], live: Mapping[str, Any]) -> Optional[Outcome]:
    """Why the pinned decision starts nothing on the ``live`` facts, else ``None``: its first action may be asked for."""
    changes = pin_changes(pins, live)
    if not changes:
        return None
    return Outcome("stale", "evidence_changed", "; ".join(changes), release="review the current evidence with the owner")


def unproven(pins: Mapping[str, Any]) -> Optional[Outcome]:
    gaps = pin_gaps(pins)
    return Outcome("unproven", "missing_proof", "not started automatically: " + "; ".join(gaps),
                   release="repair what is missing, then request the recorded action by hand") if gaps else None


def failure(detail: str, attempts: int, reason: str = "transient") -> Outcome:
    """A check that could not be completed, the ``attempts``-th in a row; never a hold and never progress."""
    if attempts < ESCALATE_AFTER:
        return Outcome("retrying", reason, detail, "Factonio", "retried automatically")
    return Outcome("escalated", reason, detail, release="repair the cause; it is checked again every hour")


def schedule(outcome: Outcome, attempts: int, now: float) -> Optional[float]:
    """When to check again (``None``: final)."""
    backoff = RETRY_BASE_S * 2 ** min(max(0, attempts - 1), ESCALATE_AFTER)  # an escalated failure counts on without end
    waits = {"held": HOLD_RECHECK_S, "retrying": backoff, "escalated": ESCALATED_RECHECK_S}
    wait = waits.get({ROUTE_RETRYING: "retrying", ROUTE_ESCALATED: "escalated"}.get(outcome.reason, outcome.disposition))
    return None if wait is None else now + wait


def routed(outcome: Outcome, routing: Optional[str], attempts: int) -> Outcome:
    """``outcome`` of a queued Card whose proven completion route was not stored (``routing`` ``failed``): the Card counts
    as queued, but its route is still owed, retried like any transient failure."""
    if outcome.disposition != "queued" or routing != ROUTE_FAILED:
        return outcome
    late = attempts >= ESCALATE_AFTER
    return outcome._replace(
        reason=ROUTE_ESCALATED if late else ROUTE_RETRYING, responsible=PM if late else "Factonio",
        release="repair the cause; the subscription is tried again every hour" if late else "the subscription is retried",
        detail=f"{outcome.detail}, but its completion subscription could not be stored")


def result_of(outcome: Outcome) -> str:
    """The Trail ``result`` of ``outcome``: `RESULTS`, except that a route that stays unstored is the PM's to repair."""
    return "escalated" if outcome.reason == ROUTE_ESCALATED else RESULTS[outcome.disposition]


def replaces_escalation(outcome: Outcome) -> bool:
    """Does the row of ``outcome`` take the place of the decision's open escalation: recovered from, or escalated anew?"""
    return outcome.disposition in ("queued", "handoff", "escalated")


def timely(outcome: Outcome, origin: str, elapsed_s: Optional[float]) -> bool:
    """Does this outcome count toward the owner's target: an automatic Card or a policy hold, observed within `TARGET_S`
    of the recorded decision? Unknown timing or another origin earns no credit, nor does a PM handoff by itself: it is
    neither a Card nor a hold, and stays in the cohort as a miss."""
    return elapsed_s is not None and 0 <= elapsed_s <= TARGET_S and origin == "automatic" \
        and outcome.disposition in ("queued", "held")


def continued_unit(pins: Mapping[str, Any]) -> str:
    return f"Unit `{pins['unit']}`" if pins.get("unit") else "the Workstream's implicit Unit"


def first_action_brief(pins: Mapping[str, Any], decision_id: str) -> str:
    """The bounded task text of an automatic first action: identities only, never recorded prose."""
    return (f"Continue {continued_unit(pins)} under the owner's Retry-limit decision `{decision_id}` "
            f"(`{pins['choice']}`) on assessment Card `{pins['assessment']['card_id']}`. The scope stays that of Build "
            f"Card `{pins['build']['card_id']}`; the delivery that was reviewed is "
            f"`{target_label(pins['repo']['repo'], pins['target'])}`. The sections below carry the decision and the evidence.")


def render_continuation(pins: Mapping[str, Any], decision_id: str) -> str:
    """The section of a decision's first Build that names the reviewed delivery it continues."""
    return ("\n## Reviewed Delivery\n"
            f"The owner's Retry-limit decision `{decision_id}` was made on "
            f"`{target_label(pins['repo']['repo'], pins['target'])}`, the reviewed delivery of the work of Build Card "
            f"`{pins['build']['card_id']}`. Start from that commit, not from the default branch, keep its commits and "
            "never start a second Change.\n")


def verification_handoff(pins: Mapping[str, Any], repair: Any) -> dict[str, Any]:
    """The PM's follow-up of a ``verification_problem``: the affected evidence, the repair the assessment asks for
    (reported text, never an instruction) and what must be checked again."""
    where = target_label(pins["repo"]["repo"], pins["target"])
    return {"addressed_to": PM, "affected_findings": list(pins.get("findings") or ()),
            "affected_receipts": list(pins.get("receipts") or ()), "affected_round": pins["round"],
            "repair_needed": " ".join(str(repair or "").split())[:1000] or "see the assessment Card",
            "recheck": f"repair the verification evidence, then Verify `{where}` again; no Build follows this decision"}
