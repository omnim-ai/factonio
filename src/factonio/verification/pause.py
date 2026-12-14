"""Pure Core: Workstream pause state, the safe-resume plan and forge-write intent (zero I/O).

The Decision Trail is the authority: a Workstream is paused while its newest ``pause_workstream`` /
``resume_workstream`` row is a pause (`pause_state`). `resume_plan` decides, from facts the shell gathered, what a
resume releases, invalidates, unblocks and starts, and refuses (``state_unknown``) whenever a fact it needs is
missing. The shell is `orchestrator.pause`; nothing here reads a store, spawns a process or calls a forge.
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


def refusal_for(latest: Mapping[str, Mapping[str, Any]], workstream: str, action: str) -> Optional[str]:
    """The `pause_refusal` for ``action`` when ``latest`` (`trail.pause.latest_pause_rows`) says ``workstream`` is
    paused, else ``None``."""
    state = pause_state([latest[workstream]] if workstream in latest else [])
    return pause_refusal(workstream, state["decision"]["id"], action) if state["paused"] else None


def _head(value: Any) -> Optional[str]:
    return value.lower() if is_full_sha(value) else None


def _held_verdict(card: Mapping[str, Any]) -> tuple[str, Optional[str]]:
    """``(release | invalidate | unknown, reason)`` for one held Card."""
    target = _head(card.get("target_head"))
    if card.get("phase") not in HEAD_BOUND_PHASES or target is None:
        return "release", None
    current = _head(card.get("current_head"))
    if current is None:
        return "unknown", f"the branch head of held card {card.get('card_id')} cannot be resolved"
    return ("release", None) if current == target else ("invalidate", INVALIDATED_REASON)


def _missing_verification(build: Mapping[str, Any], verified: frozenset[str]) -> tuple[str, Optional[str]]:
    """``(start | skip | unknown | no_target, reason)`` for one Build that finished during the pause."""
    if not build.get("branch") and build.get("pr_number") is None:
        return "no_target", None
    current = _head(build.get("current_head"))
    if current is None:
        return "unknown", f"the branch head of finished build {build.get('card_id')} cannot be resolved"
    return ("skip", None) if current in verified else ("start", None)


def _plan_held(held: Sequence[Mapping[str, Any]], plan: dict[str, Any]) -> None:
    for card in held:
        verdict, reason = _held_verdict(card)
        if verdict == "unknown":
            plan["unknown"].append(reason)
        elif verdict == "invalidate":
            plan["invalidated"].append({"card_id": card["card_id"], "reason": reason})
        else:
            plan["released"].append(card["card_id"])


def _plan_builds(builds: Sequence[Mapping[str, Any]], verified: frozenset[str], plan: dict[str, Any]) -> None:
    for build in builds:
        verdict, reason = _missing_verification(build, verified)
        if verdict == "unknown":
            plan["unknown"].append(reason)
        elif verdict == "no_target":
            plan["next_steps"].append(f"Build {build['card_id']} finished without a recorded branch head; start its "
                                      "Verification once it reports one.")
        elif verdict == "start":
            plan["start"].append({"card_id": build["card_id"], "repo": build.get("repo"), "branch": build.get("branch"),
                                  "pr_number": build.get("pr_number"), "head_sha": _head(build["current_head"]),
                                  "base_branch": build.get("base_branch"), "unit": build.get("unit")})


def resume_plan(facts: Mapping[str, Any]) -> dict[str, Any]:
    """The resume decision over gathered ``facts``; ``state_unknown`` (with ``reasons``) refuses the whole resume.

    ``facts``: ``readable`` (every store read), ``held`` (``card_id``, ``phase``, ``target_head``,
    ``current_head``), ``finished_builds`` (``card_id``, ``branch``, ``pr_number``, ``current_head``, ...),
    ``verified_heads`` (heads a live Verification Card already targets), ``blocked`` (``card_id``,
    ``block_reason``) and ``pending_decisions``. Resume approves nothing: pending decisions are only reported.
    """
    plan: dict[str, Any] = {"released": [], "invalidated": [], "start": [], "unblock": [], "unknown": [],
                            "next_steps": []}
    if facts.get("readable") is not True:
        plan["unknown"].append(str(facts.get("unreadable") or "the board, Trail or registry cannot be read"))
    _plan_held(facts.get("held") or (), plan)
    verified = frozenset(h for h in (_head(v) for v in facts.get("verified_heads") or ()) if h)
    _plan_builds(facts.get("finished_builds") or (), verified, plan)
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
    for row in rows:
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
    "RESUME_WORKSTREAM_DECISION", "TERMINAL_STATUSES", "forge_operations", "pause_refusal", "pause_state",
    "refusal_for", "resume_plan",
]
