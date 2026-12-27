"""What follows a recorded Retry-limit decision (Pure Core, zero I/O).

- **Wake**: which one keyed session the decision may wake (`wake_session_key`) and the continuation request it is sent
  (`wake_notice`), read by the Thin Shell `orchestrator.retry_wake`. A wake is a courtesy, never proof of work.
- **Continuation**: the one first action the decision owes, read by `orchestrator.retry_pins` for every request, automatic
  or by hand. Its pins are the evidence the owner decided on; incomplete ones (`pin_gaps`) never authorize anything, and
  others only while they are true (`pin_changes`). `committed_action` is the one reading of what was already started, apart
  from whether anything may start now: the exact action, nothing, or a conflict that neither starts nor allows more work.
  `delivery_change` is the one comparison of the reviewed delivery with what Git or the forge shows.
  `schedule` bounds rechecks: a policy hold is rechecked on a fixed cadence, a transient failure backs off and is
  escalated to the PM after `ESCALATE_AFTER` attempts, and everything else is final.
"""

from __future__ import annotations

import re
from typing import Any, Mapping, NamedTuple, Optional, Sequence

from ..foundation.retry_decision import decide_again
from .delivery_target import stamped_integration
from .panel import classify_phase_from_card
from .retry_assessment import amendment_binding_failures, parse_amendment_stamp, parse_retry_decision_stamp
from .review_correction import (
    RetryRoute, assessment_stamps, card_route, header_stamp, parse_mandatory_findings, stamped_for,
)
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
AMENDMENT_REASON: dict[str, str] = {"different_approach": "approach", "spec_conflict": "spec_conflict"}
_PINNED: dict[str, str] = {
    "board": "the board was moved or replaced", "origin": "the Workstream's start record changed",
    "repo": "the Repository's registration changed", "mode": "the Workstream's mode changed",
    "effect": "the choice has another effect now", "assessment": "the assessment was re-run or replaced",
    "accepted": "the assessment was edited", "proof": "the review no longer proves one delivery of the assessed Build",
    "build": "a newer Build or Build run exists", "target": "the reviewed delivery changed",
    "route": "the target base or stack changed", "integration": "the integration branch changed",
    "round": "a newer Verify round exists", "evidence": "the review evidence changed", "spec": "spec.md changed",
}
_REQUIRED = tuple(name for name in _PINNED if name != "integration") + ("workstream", "choice")
_MARK_RE = re.compile(r"Retry decision `([^`\s]+)` started Card `([^`\s]+)`\.")
_CONTINUATION_LABEL = "- Retry continuation:"
_CHANGE_RE = re.compile(r"^- Current Change: (`[^`\n]+`)[ \t]*$", re.MULTILINE)
_CONTINUATION_RE = re.compile(rf"^{_CONTINUATION_LABEL} `((?:automatic|manual)` of `[^`\n]+)`[ \t]*$", re.MULTILINE)
# The Trail ``result`` of each disposition: what waits for the PM reads as an open escalation.
RESULTS: dict[str, str] = {
    "queued": "spawned", "held": "held", "handoff": "needs_input", "stale": "refused", "unproven": "needs_input",
    "conflict": "conflict", "retrying": "retrying", "escalated": "escalated",
}


class Outcome(NamedTuple):
    """What one check found: a `RESULTS` disposition, a stable reason code and its text, who acts next, what releases or
    settles it, the Card it is about and whether the action was otherwise ``eligible`` (a hold that could not prove it
    earns no credit)."""

    disposition: str
    reason: str
    detail: str
    responsible: str = PM
    release: str = ""
    card_id: Optional[str] = None
    eligible: bool = True

    @property
    def key(self) -> str:
        """Its identity: the same key again is no transition."""
        return ":".join((self.disposition, self.reason, self.card_id or "-"))


def retired(key: str) -> Optional[Outcome]:
    """The outcome ``key`` again when it ended the decision's automatic start: a later check only observes."""
    disposition, reason, card = (key.split(":") + ["", ""])[:3]
    return Outcome(disposition, reason, "the automatic start ended", card_id=None if card == "-" else card) \
        if disposition in ("stale", "unproven", "conflict") else None


def target_label(repo: str, target: Mapping[str, Any]) -> str:
    """``owner/repo#7@<head>`` or ``<branch>@<head>``."""
    where = target["branch"] if target.get("pr_number") is None else f"{repo}#{target['pr_number']}"
    return f"{where}@{target['head_sha']}"


def change_label(repo: str, target: Mapping[str, Any]) -> str:
    """The reviewed delivery as an amendment Card's ``- Current Change:`` names it."""
    return f"`{target_label(repo, target)}`" if target.get("pr_number") is None else f"`{repo}#{target['pr_number']}`"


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


class LiveDelivery(NamedTuple):
    """The reviewed branch or Change as it is now. ``base_branch`` of a local one: the reviewed base while it exists."""

    head_sha: Optional[str]
    base_branch: Optional[str]
    state: str = "open"


def delivery_change(target: Mapping[str, Any], live: LiveDelivery) -> Optional[str]:
    """How the delivery differs from the reviewed ``target``, as text with both identities; ``None``: it does not."""
    local, wrong = target.get("pr_number") is None, None
    if live.state != "open":
        wrong = "the reviewed Change is not open"
    elif live.head_sha != target["head_sha"] or not local and live.base_branch != target["base_branch"]:
        wrong = "the reviewed local branch is missing or moved off its reviewed head" if local else \
            "the reviewed Change is no longer at its reviewed head and base"
    elif live.base_branch != target["base_branch"]:
        wrong = "the base branch of the reviewed delivery is missing"
    return wrong and (f"{wrong} (reviewed: {target['head_sha']} on {target['base_branch']}; now: {live.head_sha or 'missing'} "
                      f"on {live.base_branch or 'missing'}, {live.state})")


def admission(pins: Mapping[str, Any], card_id: str, origin: str, policy: Any = None) -> dict[str, Any]:
    """What the last check before Card ``card_id`` commits must have observed for it to be the decision's action, and the
    publish ``policy`` its Card was written for."""
    return {"card_id": card_id, "origin": origin, "delivery": target_label(pins["repo"]["repo"], pins["target"]),
            "base_branch": pins["target"]["base_branch"], "publish_policy": policy}


def observed_drift(pins: Mapping[str, Any], live: Optional[LiveDelivery]) -> Optional[dict[str, Any]]:
    """What to report of a delivery seen ``live`` after the action was admitted (``None``: it could not be read): the reviewed
    and the observed identity and the safe next step. ``None`` while it is where it was reviewed."""
    target = pins["target"]
    changed = "the reviewed delivery could not be read after the Card was created" if live is None else delivery_change(target, live)
    return None if changed is None else {
        "detail": changed, "reviewed": {k: target[k] for k in ("head_sha", "base_branch")},
        "observed": None if live is None else live._asdict(),
        "next": "the Card stays on the reviewed delivery and nothing is started again; compare the delivery with it before that work is "
                "published, and Verify what is there then"}


def pin_gaps(pins: Mapping[str, Any]) -> list[str]:
    """What the recorded evidence does not prove, so nothing may start from it."""
    return [*map(str, pins.get("gaps") or ()), *(f"no recorded {name}" for name in _REQUIRED if not pins.get(name))]


def reviewed_gaps(pins: Mapping[str, Any], reviewed: Optional[Mapping[str, Any]]) -> list[str]:
    """Which of the terms the owner confirmed (``evidence.reviewed`` of a reviewed decision, ``None``: another one) the
    evidence read for it contradicts. A base the review showed as not settled contradicts nothing."""
    if reviewed is None:
        return []
    change, target, build = reviewed["change"], pins.get("target") or {}, pins.get("build") or {}
    where = "branch" if change["pr_number"] is None else "pr_number"
    judged, run = reviewed.get("assessment"), pins.get("assessment")
    pairs = {
        "assessment run": (judged, judged and run), "effect": (reviewed["effect"], pins.get("effect")), "mode": (reviewed["mode"], pins.get("mode")),
        "Build": ((reviewed["build_card_id"], reviewed["build_run_id"]), (build.get("card_id"), build.get("run_id"))),
        "delivery": ((change["pr_number"], change[where], reviewed["reviewed_head_sha"]),
                     (target.get("pr_number"), target.get(where), target.get("head_sha"))),
        "base": (change["base_branch"], change["base_branch"] and target.get("base_branch"))}
    return [f"the {name} is not the one the owner reviewed" for name, (said, read) in pairs.items() if said != read]


def pin_changes(pins: Mapping[str, Any], live: Mapping[str, Any]) -> list[str]:
    """Which pinned facts are no longer true, as text; a fact that cannot be proven now has changed. Only another round is
    called a newer one."""
    return ["no recorded round proves the delivery any more" if name == "round" and not live.get(name) else text
            for name, text in _PINNED.items() if name in pins and pins[name] != live.get(name)]


def rerun_only(pins: Mapping[str, Any], live: Mapping[str, Any]) -> bool:
    """Did only the assessment Card run again since a *reviewed* decision, whose own run still reads as accepted? Such a
    decision keeps its use by hand; it never starts anything by itself."""
    then, now = pins.get("assessment") or {}, live.get("assessment") or {}
    return pins.get("reviewed") is True and pin_changes(pins, live) == [_PINNED["assessment"]] \
        and then.get("card_id") == now.get("card_id")


def first_action_key(decision_id: str) -> str:
    """The idempotency key of a first Build whose request named none: unlike the body, no edit of the Card changes it."""
    return f"retry-continuation:{decision_id}"


def commit_mark(decision_id: str, card_id: str) -> str:
    """The comment on the assessment Card that commits with the first action's Card, so that it outlives that Card and is
    never there without one."""
    return f"Retry decision `{decision_id}` started Card `{card_id}`."


def marked_card(comment: Any) -> Optional[tuple[str, str]]:
    """``(decision, Card)`` of a `commit_mark`."""
    found = _MARK_RE.fullmatch(str(comment))
    return None if found is None else (found[1], found[2])


def names_decision(card: Mapping[str, Any], decision_id: str) -> bool:
    """Is the Card's header stamped with the decision?"""
    return decision_id in (parse_retry_decision_stamp(card.get("body")), parse_amendment_stamp(card.get("body")))


def _build_binds(card: Mapping[str, Any], pins: Mapping[str, Any], decision_id: str) -> bool:
    """Is the Card the Build of the decision, on the reviewed route, owing exactly the assessed findings?"""
    body, want = card.get("body"), RetryRoute(**pins["route"])
    route, bound = card_route(body), stamped_integration(body)
    try:
        owed = parse_mandatory_findings(body) or []
    except ValueError:
        return False
    return classify_phase_from_card(card) == "build" and parse_retry_decision_stamp(body) == decision_id \
        and (route if bound is None else route._replace(base_branch=bound[0])) == want \
        and sorted(owed) == sorted(pins.get("owed") or ()) \
        and decision_id[2:10] in str(card.get("branch_name"))


def _binds(card: Mapping[str, Any], pins: Mapping[str, Any], decision_id: str, sections: Sequence[str],
           admitted: Optional[Mapping[str, Any]]) -> bool:
    """Does the Card prove exactly what was approved: its scope, delivery, obligations and the ``sections`` it was given,
    and was it ``admitted`` on just that?"""
    unit, body, repo = pins.get("unit"), str(card.get("body")), pins["repo"]["repo"]
    stamp = parse_continuation_stamp(body)
    if stamp is None or admitted is None or any(s not in body for s in sections) or stamp[1] != target_label(repo, pins["target"]) \
            or {k: v for k, v in admitted.items() if k != "observed_at"} != admission(
                pins, str(card["id"]), stamp[0], admitted.get("publish_policy")) \
            or assessment_stamps(body) != (repo, pins["workstream"], unit) or not stamped_for(body, unit):
        return False
    if FIRST_ACTION[pins["effect"]] == "build":
        return _build_binds(card, pins, decision_id)
    return FIRST_ACTION[pins["effect"]] == "amendment" and pins["choice"] in AMENDMENT_REASON \
        and header_stamp(_CHANGE_RE, body) == change_label(repo, pins["target"]) and not amendment_binding_failures(
            card, workstream=pins["workstream"], unit=unit, reason=AMENDMENT_REASON[pins["choice"]], decision_id=decision_id)


class History(NamedTuple):
    """All the stores say of the Cards a decision started: every Card of its Workstream (any status and assignee), those its
    assessment Card names (`commit_mark`; ``None``: that Card is gone), those the Trail says were spawned for it and what
    the last attempt was ``admitted`` on, which alone proves no commit."""

    cards: Sequence[Mapping[str, Any]]
    marked: Optional[Sequence[str]]
    spawned: Sequence[str] = ()
    admitted: Optional[Mapping[str, Any]] = None


def committed_action(seen: History, pins: Mapping[str, Any], decision_id: str, sections: Sequence[str] = ()
                     ) -> tuple[Optional[Outcome], Optional[Mapping[str, Any]]]:
    """``(outcome, Card)`` of what was started under the decision, whoever asked and whatever is allowed now. ``queued``: its
    one first action, proven by the board, its admission and its text. ``(None, None)``: provably nothing, because the board
    that would name a committed Card names none. Anything else is a conflict. ``sections`` are what its Card was given."""
    held, tried = {str(c["id"]) for c in seen.cards}, str((seen.admitted or {}).get("card_id") or "")
    named = [*(seen.marked or ()), *seen.spawned, *([tried] if tried and seen.marked is None else [])]
    lost = next((c for c in named if c not in held), None)
    if lost is not None:
        return Outcome("conflict", "card_missing", "a Card was created for this decision that the board no longer has; it is not "
                       "created again", release="settle this decision by hand", card_id=lost), None
    used = board_order([c for c in seen.cards if names_decision(c, decision_id) or str(c["id"]) in named])
    if not used:
        return None, None
    card, card_id = used[0], str(used[0]["id"])
    if not pin_gaps(pins) and seen.marked in (None, [card_id]) and _binds(card, pins, decision_id, sections, seen.admitted):
        return Outcome("queued", "first_action", "the first action this decision allows exists", "the Kanban dispatcher",
                       "follow the linked Card", card_id), card
    return Outcome("conflict", "other_action", "a Card created under this decision does not prove the reviewed delivery, scope "
                   "and obligations it was decided on; nothing else starts", release="settle that Card by hand" + (
                       f", then {way_on(pins)}" if pin_gaps(pins) else ""), card_id=card_id), card


def allows_later_build(found: Optional[Outcome], pins: Mapping[str, Any]) -> bool:
    """May a Build the Retry limit just allowed be a *later* one? Only after the proven first action of a decision that allows
    more than one, whose rejection and budget rules then judge the new round by its own evidence."""
    return found is not None and found.disposition == "queued" and pins.get("effect") in ("directed_build", "amendment")


def continuation_step(pins: Mapping[str, Any], live: Mapping[str, Any]) -> Optional[Outcome]:
    """Why the pinned decision starts nothing on the ``live`` facts, else ``None``: its first action may be asked for."""
    changes = pin_changes(pins, live)
    if not changes:
        return None
    return Outcome("stale", "evidence_changed", "; ".join(changes), release=way_on(pins))


def unproven(pins: Mapping[str, Any]) -> Optional[Outcome]:
    gaps = pin_gaps(pins)
    return Outcome("unproven", "missing_proof", "the evidence was incomplete when the decision was recorded: " + "; ".join(gaps),
                   release=way_on(pins)) if gaps else None


def way_on(pins: Mapping[str, Any], *, ended: bool = False, archived: Optional[str] = None) -> str:
    """What still leads on once the pinned decision starts nothing; ``ended``: its assessment ran again already;
    ``archived``: its reviewed Build, when that was archived since."""
    if ended or pin_gaps(pins):
        return decide_again(archived)
    again = [] if pins.get("reviewed") else [
        f"run the assessment Card again to end this decision, then {decide_again(None)}" if archived is None else decide_again(archived)]
    return "; or ".join(["restore what was reviewed and request the action by hand", *again])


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


def elapsed(recorded: float, now: float, created: Optional[float], observed: Optional[float] = None) -> Optional[float]:
    """The longest time that can have passed from the recorded decision to its Card, which exists only once its last check
    ``observed`` the delivery, whatever second it was ``created`` in; or, without a Card, to ``now``. ``None`` when the clocks
    contradict that order or do not say when it was."""
    if now < recorded:
        return None
    if created is None:
        return now - recorded
    if observed is None or created + 1 <= recorded or created > now or not recorded - 1 < observed < now + 1:
        return None
    return max(min(created + 1, now), observed) - recorded


def timely(outcome: Outcome, origin: str, elapsed_s: Optional[float]) -> bool:
    """Does this outcome count toward the owner's target: an automatic Card or a policy hold on otherwise eligible work,
    observed within `TARGET_S` of the recorded decision? Unknown timing or another origin earns no credit, nor does a PM
    handoff by itself: it is neither a Card nor a hold, and stays in the cohort as a miss."""
    return elapsed_s is not None and 0 <= elapsed_s <= TARGET_S and origin == "automatic" and outcome.eligible \
        and outcome.disposition in ("queued", "held")


def is_running(card: Mapping[str, Any], run: Mapping[str, Any]) -> bool:
    """Does a worker execute the Card now: is its newest ``run`` the one the running Card names, started and not ended?"""
    return card.get("status") == "running" and run.get("id") is not None and card.get("current_run_id") == run["id"] \
        and bool(run.get("started_at")) and run.get("ended_at") is None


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


def verification_handoff(pins: Mapping[str, Any]) -> dict[str, Any]:
    """The PM's follow-up of a ``verification_problem``: the affected evidence, the repair and what must be checked again.
    Only an assessment that found the fault in verification itself names the repair; what another one recommends is context
    (reported text, never an instruction)."""
    where, said = target_label(pins["repo"]["repo"], pins["target"]), pins["accepted"]["outcome"]
    advice = " ".join(str(said.get("recommendation") or "").split())[:1000]
    agreed = said.get("outcome") == "verification_problem"
    return {"addressed_to": PM, "affected_findings": list(pins.get("findings") or ()),
            "affected_receipts": list(pins.get("receipts") or ()), "affected_round": pins["round"],
            "repair_needed": advice if agreed and advice else
            "correct the verification evidence of the affected findings and receipts; no product change is asked for",
            "assessment_context": None if agreed else {"outcome": said.get("outcome"), "recommendation": advice},
            "recheck": f"repair the verification evidence, then Verify `{where}` again; no Build follows this decision"}
