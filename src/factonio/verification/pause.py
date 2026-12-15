"""Pure Core: Workstream pause state, the owner's resume plan and the forge operations a pause reports (zero I/O).

The Decision Trail is the authority: a Workstream is paused while its newest ``pause_workstream`` /
``resume_workstream`` row is a pause (`pause_state`). `resume_plan` decides, from facts the shell gathered just now,
what a resume releases, invalidates, unblocks and starts, and refuses (``state_unknown``) whenever a fact it needs is
missing; nothing here reads a stored plan. The shell is `orchestrator.pause` / `orchestrator.pause_actions`.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from ..foundation.validators import is_full_sha
from ..foundation.vocabulary import (
    PAUSE_WORKSTREAM_DECISION,
    RESUME_WORKSTREAM_DECISION,
    SPECIALIST_PHASE,
    VERIFY_PHASES,
    WORKSTREAM_PAUSE_DECISIONS,
)

# A worker that must stop at a published Change blocks with this reason prefix; resume unblocks exactly those.
PAUSE_BLOCK_PREFIX = "workstream_paused:"
# Held Cards whose target revision is checked against the live branch head before they are released.
HEAD_BOUND_PHASES: frozenset[str] = frozenset({*VERIFY_PHASES, SPECIALIST_PHASE, "verify-formal"})
# Trail decisions that sent something to a forge, with the results that mean it was sent.
FORGE_DECISIONS: Mapping[str, frozenset[str]] = {
    "publish_change": frozenset({"published"}),
    "land_change": frozenset({"merged", "queued"}),
    "restack_change": frozenset({"continuous", "reverify_required"}),
}
TERMINAL_STATUSES = frozenset({"done", "archived"})
INVALIDATED_REASON = "The commit it was held for is no longer the branch head."


def pause_state(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """``{paused, decision}`` from one Workstream's Trail rows, newest first: the first pause / resume row decides;
    other decisions are ignored. ``decision`` is that row (``None`` when the Workstream was never paused)."""
    for row in rows:
        name = row.get("decision")
        if name in WORKSTREAM_PAUSE_DECISIONS:
            return {"paused": name == PAUSE_WORKSTREAM_DECISION, "decision": row}
    return {"paused": False, "decision": None}


def pause_refusal(workstream: str, decision_id: Any, action: str) -> str:
    """The refusal every gated action returns while ``workstream`` is paused (names the pause decision)."""
    return (f"Workstream {workstream!r} is paused (decision {decision_id}): {action} is refused until the owner "
            f"runs `hermes factonio resume {workstream}`.")


def _required_reviewer_ids(evidence: Mapping[str, Any]) -> list[Any]:
    """The Card id of every ``required`` reviewer on the round's recorded specialist roster (``None`` for one never
    created); a roster that is present but unreadable yields ``[None]``."""
    roster = evidence.get("specialists")
    if roster is None:
        return []
    reviewers = roster.get("reviewers") if isinstance(roster, Mapping) else None
    if not isinstance(reviewers, list) or not all(isinstance(r, Mapping) for r in reviewers):
        return [None]
    return [r.get("card_id") for r in reviewers if r.get("role") == "required"]


def round_card_ids(evidence: Mapping[str, Any]) -> Optional[list[str]]:
    """Every Card a recorded Verification round (``spawn_verify`` evidence) requires: the Code Check, the Behavior
    Check unless a Mechanical Checks receipt replaced it, both Cards of every Panel lane, and every required reviewer
    on its specialist roster; ``None`` when one is missing (a partial round never counts as started)."""
    lanes = evidence.get("panel_lanes")
    if isinstance(lanes, list) and lanes:
        pairs = [(lane.get("verify_code_task_id"), lane.get("verify_behavior_task_id"))
                 for lane in lanes if isinstance(lane, Mapping)]
        ids = [i for pair in pairs for i in pair] if len(pairs) == len(lanes) else [None]
    else:
        ids = [evidence.get("verify_code_task_id")]
        if evidence.get("blackbox_mode") != "mechanical_only":
            ids.append(evidence.get("verify_behavior_task_id"))
    ids.extend(_required_reviewer_ids(evidence))
    return [str(i) for i in ids] if all(isinstance(i, str) and i for i in ids) else None


def _head(value: Any) -> Optional[str]:
    return value.lower() if is_full_sha(value) else None


def _held_verdict(card: Mapping[str, Any]) -> tuple[str, Optional[str]]:
    """``(release | invalidate | unknown, reason)`` for one held Card: a head-bound one needs its recorded commit
    and its branch's live head."""
    if card.get("phase") not in HEAD_BOUND_PHASES:
        return "release", None
    target = _head(card.get("target_head"))
    if target is None:
        return "unknown", f"held card {card.get('card_id')} records no commit to check against its branch"
    current = _head(card.get("current_head"))
    if current is None:
        return "unknown", f"the branch head of held card {card.get('card_id')} cannot be resolved"
    return ("release", None) if current == target else ("invalidate", INVALIDATED_REASON)


def verification_key(fact: Mapping[str, Any], head: Any) -> Optional[tuple[Any, ...]]:
    """The identity a Verification round is de-duplicated on: ``(repo, target kind, target, unit, head)``, ``None``
    without a full head or a target. Workstream is implicit: callers only compare facts of one Workstream."""
    sha = _head(head)
    if sha is None:
        return None
    number = fact.get("pr_number")
    if isinstance(number, int) and not isinstance(number, bool):
        target: tuple[str, Any] = ("pr", number)
    elif isinstance(fact.get("branch"), str) and fact["branch"]:
        target = ("branch", fact["branch"])
    else:
        return None
    repo = fact.get("repo")
    return (repo.lower() if isinstance(repo, str) else None, *target, fact.get("unit"), sha)


def newest_builds(builds: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The newest Build Card of each Unit (``builds`` in creation order), when it is ``done``: only those can owe
    Verification (a newer Build that is queued, running or held owes none yet)."""
    newest: dict[Any, Mapping[str, Any]] = {}
    for build in builds:
        newest[build.get("unit")] = build
    return [b for b in newest.values() if b.get("status") == "done"]


def _verification_verdict(build: Mapping[str, Any], verified: frozenset[tuple[Any, ...]],
                          failed: frozenset[tuple[Any, Any]]) -> tuple[str, Optional[str]]:
    """``(start | skip | failed | unknown | no_target, reason)`` for one candidate Build."""
    if not build.get("branch") and build.get("pr_number") is None:
        return "no_target", None
    current = _head(build.get("current_head"))
    if current is None:
        return "unknown", f"the branch head of build {build.get('card_id')} cannot be resolved"
    if verification_key(build, current) in verified:
        return "skip", None
    return ("failed", None) if (current, build.get("unit")) in failed else ("start", None)


def _plan_held(held: Sequence[Mapping[str, Any]], plan: dict[str, Any]) -> None:
    for card in held:
        verdict, reason = _held_verdict(card)
        if verdict == "unknown":
            plan["unknown"].append(reason)
        elif verdict == "invalidate":
            plan["invalidated"].append({"card_id": card["card_id"], "reason": reason})
        else:
            plan["released"].append(card["card_id"])


def _plan_builds(facts: Mapping[str, Any], plan: dict[str, Any]) -> None:
    verified = frozenset(k for k in (verification_key(v, v.get("head_sha")) for v in facts.get("verified") or ())
                         if k is not None)
    failed = frozenset((_head(f.get("head_sha")), f.get("unit")) for f in facts.get("mv_failed") or ())
    for build in facts.get("builds") or ():
        verdict, reason = _verification_verdict(build, verified, failed)
        if verdict == "unknown":
            plan["unknown"].append(reason)
        elif verdict == "failed":
            plan["next_steps"].append(f"Mechanical Verification failed for build {build['card_id']} at its head; "
                                      "fix it before Verification can start.")
        elif verdict == "start":
            plan["start"].append({"card_id": build["card_id"], "repo": build.get("repo"), "branch": build.get("branch"),
                                  "pr_number": build.get("pr_number"), "head_sha": _head(build["current_head"]),
                                  "base_branch": build.get("base_branch"), "unit": build.get("unit")})


def resume_plan(facts: Mapping[str, Any]) -> dict[str, Any]:
    """The resume decision over ``facts`` gathered now; ``state_unknown`` (with ``unknown`` reasons) refuses it.

    ``facts``: ``held`` (``card_id``, ``phase``, ``target_head``, ``current_head`` of every Card under an open hold),
    ``builds`` (`newest_builds` with ``branch`` / ``pr_number``, ``repo``, ``unit``, ``current_head``), ``verified``
    (``repo``, ``branch`` / ``pr_number``, ``unit``, ``head_sha`` of each round whose `round_card_ids` are all live),
    ``mv_failed`` (``head_sha``, ``unit`` of each failed Mechanical Verification), ``blocked`` (``card_id``,
    ``block_reason``) and ``pending_decisions``. Resume approves nothing: pending decisions are only reported.
    """
    plan: dict[str, Any] = {"released": [], "invalidated": [], "start": [], "unblock": [], "unknown": [],
                            "next_steps": []}
    _plan_held(facts.get("held") or (), plan)
    _plan_builds(facts, plan)
    plan["unblock"] = [c["card_id"] for c in facts.get("blocked") or ()
                       if str(c.get("block_reason") or "").startswith(PAUSE_BLOCK_PREFIX)]
    pending = facts.get("pending_decisions")
    if type(pending) is not int or pending < 0:
        plan["unknown"].append("the pending owner decisions cannot be counted")
        pending = 0
    plan["pending_decisions"] = pending
    if pending:
        plan["next_steps"].append(f"{pending} owner decision(s) are still waiting; resuming approved none of them.")
    plan["state_unknown"] = bool(plan["unknown"])
    return plan


def forge_operations(rows: Sequence[Mapping[str, Any]], since: str) -> list[dict[str, Any]]:
    """Forge writes the Trail recorded at or after ``since`` (ISO-8601), newest first, as
    ``{card_id, kind, url, head_sha}``; refused or failed attempts sent nothing and are skipped."""
    out = []
    for row in sorted(rows, key=lambda r: str(r.get("ts") or ""), reverse=True):
        sent = FORGE_DECISIONS.get(str(row.get("decision") or ""))
        if sent is None or row.get("result") not in sent or str(row.get("ts") or "") < since:
            continue
        raw = row.get("evidence")
        evidence: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        head = evidence.get("head_sha") or evidence.get("new_head_sha")
        out.append({"card_id": row.get("card_id") or None, "kind": row["decision"],
                    "url": evidence.get("url") if isinstance(evidence.get("url"), str) else None,
                    "head_sha": _head(head)})
    return out


__all__ = [
    "FORGE_DECISIONS", "HEAD_BOUND_PHASES", "INVALIDATED_REASON", "PAUSE_BLOCK_PREFIX", "PAUSE_WORKSTREAM_DECISION",
    "RESUME_WORKSTREAM_DECISION", "TERMINAL_STATUSES", "forge_operations", "newest_builds", "pause_refusal",
    "pause_state", "resume_plan", "round_card_ids", "verification_key",
]
