"""Pure Core: Workstream pause state, the owner's resume plan and the forge operations a pause reports (zero I/O).

The Decision Trail is the authority: a Workstream is paused while its newest ``pause_workstream`` /
``resume_workstream`` row is a pause, or a resume whose pause still has an open hold Card (`pause_state`).
`resume_plan` decides, from facts the shell gathered just now,
what a resume releases, invalidates, unblocks and starts, and refuses (``state_unknown``) whenever a fact it needs is
missing; nothing here reads a stored plan. The shell is `orchestrator.pause` / `orchestrator.pause_actions`.
"""

from __future__ import annotations

from typing import Any, Collection, Mapping, Optional, Sequence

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
# Verify Cards: Code Check, Behavior Check, Panel lanes, specialist reviewers and Formal Check. Resume archives every
# unfinished one created before it and starts fresh rounds instead; it never releases, unblocks or reuses one.
VERIFY_CARD_PHASES: frozenset[str] = frozenset({*VERIFY_PHASES, SPECIALIST_PHASE, "verify-formal"})
# Trail decisions that sent something to a forge, with the results that mean it was sent.
FORGE_DECISIONS: Mapping[str, frozenset[str]] = {
    "publish_change": frozenset({"published"}),
    "land_change": frozenset({"merged", "queued"}),
    "restack_change": frozenset({"continuous", "reverify_required"}),
}
TERMINAL_STATUSES = frozenset({"done", "archived"})


def invalidated_reason(pause_id: Any) -> str:
    """Why resume archived an unfinished Verify Card (recorded on the Card and listed under ``invalidated``)."""
    return (f"Resume of pause {pause_id} archives every unfinished Verification Card created before it and starts "
            "a fresh full round for each Unit that is due.")


def resumed_pause_id(row: Mapping[str, Any]) -> Optional[str]:
    """The pause decision id a ``resume_workstream`` row resumed (``None`` for any other row)."""
    raw = row.get("evidence")
    pause = raw.get("pause_decision_id") if isinstance(raw, Mapping) else None
    return pause if row.get("decision") == RESUME_WORKSTREAM_DECISION and isinstance(pause, str) and pause else None


def pause_state(rows: Sequence[Mapping[str, Any]], open_hold_pauses: Collection[str] = ()) -> dict[str, Any]:
    """``{paused, decision}`` from one Workstream's Trail rows, newest first: the first pause / resume row decides;
    other decisions are ignored. ``decision`` is that row (``None`` when the Workstream was never paused).

    Resume commits its row before it creates or releases anything and completes the pause's hold Card last, so a
    resume row whose pause still has an open hold Card (``open_hold_pauses``: the pause ids of the open hold Cards on
    the pause's board) is a resume that has not finished: the Workstream stays paused, with ``resuming`` naming that
    pause id, until the owner's next resume finishes it."""
    for row in rows:
        name = row.get("decision")
        if name in WORKSTREAM_PAUSE_DECISIONS:
            resumed = resumed_pause_id(row)
            if resumed is not None and resumed in open_hold_pauses:
                return {"paused": True, "decision": row, "resuming": resumed}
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


def _target(fact: Mapping[str, Any]) -> Optional[tuple[str, Any]]:
    number = fact.get("pr_number")
    if isinstance(number, int) and not isinstance(number, bool):
        return ("pr", number)
    branch = fact.get("branch")
    return ("branch", branch) if isinstance(branch, str) and branch else None


def _repo(fact: Mapping[str, Any]) -> Optional[str]:
    repo = fact.get("repo")
    return repo.lower() if isinstance(repo, str) else None


def verification_key(fact: Mapping[str, Any], head: Any) -> Optional[tuple[Any, ...]]:
    """The identity a Verification round is matched on: ``(repo, target kind, target, unit, head)``, ``None``
    without a full head or a target. Workstream is implicit: callers only compare facts of one Workstream."""
    sha, target = _head(head), _target(fact)
    if sha is None or target is None:
        return None
    return (_repo(fact), *target, fact.get("unit"), sha)


def newest_builds(builds: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The newest Build Card of each Unit (``builds`` in creation order), when it is ``done``: only those can owe
    Verification (a newer Build that is queued, running or held owes none yet)."""
    newest: dict[Any, Mapping[str, Any]] = {}
    for build in builds:
        newest[build.get("unit")] = build
    return [b for b in newest.values() if b.get("status") == "done"]


def _same_change(row: Mapping[str, Any], build: Mapping[str, Any]) -> bool:
    return _target(row) == _target(build) and _repo(row) == _repo(build)


def is_landed(build: Mapping[str, Any], landed: Sequence[Mapping[str, Any]]) -> bool:
    """Whether a ``land_change`` row with result ``merged`` (``landed``: ``repo``, ``branch`` / ``pr_number``) names
    the Build's target."""
    return _target(build) is not None and any(_same_change(row, build) for row in landed)


def recorded_head(build: Mapping[str, Any], restacks: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """The head the Build recorded: the ``new_head_sha`` of the newest restack of its Change recorded after it finished
    (``restacks``: ``repo``, ``pr_number``, ``head_sha``, ``ts``), else the full ``head_sha`` of its handoff."""
    finished = str(build.get("completed_at") or "")
    later = [r for r in restacks if _head(r.get("head_sha")) and str(r.get("ts") or "") >= finished]
    newest = max((r for r in later if _same_change(r, build)), key=lambda r: str(r.get("ts")), default=None)
    pr = build.get("pr_number") is not None
    return _head(newest["head_sha"]) if pr and newest is not None else _head(build.get("recorded_head"))


def needs_live_head(build: Mapping[str, Any], facts: Mapping[str, Any]) -> bool:
    """Whether resume may read the Build's live branch: only a Build that recorded no head and has no land record."""
    return (recorded_head(build, facts.get("restacks") or ()) is None
            and not is_landed(build, facts.get("landed") or ()))


def _due_verdict(build: Mapping[str, Any], facts: Mapping[str, Any], completed: frozenset[tuple[Any, ...]],
                 failed: frozenset[tuple[Any, Any]]) -> tuple[str, Optional[str]]:
    """``(start | skip | failed | unknown, head or reason)`` for the newest done Build of one Unit."""
    if _target(build) is None or is_landed(build, facts.get("landed") or ()):
        return "skip", None
    head = recorded_head(build, facts.get("restacks") or ()) or _head(build.get("live_head"))
    if head is None:
        return "unknown", (f"build {build.get('card_id')} recorded no head and its branch cannot be resolved; "
                           "restore the branch, then resume again")
    if verification_key(build, head) in completed:
        return "skip", None
    return ("failed", head) if (head, build.get("unit")) in failed else ("start", head)


def _round_keys(facts: Mapping[str, Any]) -> frozenset[tuple[Any, ...]]:
    keys = (verification_key(v, v.get("head_sha")) for v in facts.get("completed") or ())
    return frozenset(k for k in keys if k is not None)


def _plan_builds(facts: Mapping[str, Any], plan: dict[str, Any]) -> None:
    completed = _round_keys(facts)
    failed = frozenset((_head(f.get("head_sha")), f.get("unit")) for f in facts.get("mv_failed") or ())
    for build in facts.get("builds") or ():
        verdict, value = _due_verdict(build, facts, completed, failed)
        if verdict == "unknown":
            plan["unknown"].append(value)
        elif verdict == "failed":
            plan["next_steps"].append(f"Mechanical Verification failed for build {build['card_id']} at its head; "
                                      "fix it before Verification can start.")
        elif verdict == "start":
            plan["start"].append({"card_id": build["card_id"], "repo": build.get("repo"), "branch": build.get("branch"),
                                  "pr_number": build.get("pr_number"), "head_sha": value,
                                  "base_branch": build.get("base_branch"), "unit": build.get("unit")})


def resume_plan(facts: Mapping[str, Any]) -> dict[str, Any]:
    """The resume decision over ``facts`` gathered now; ``state_unknown`` (with ``unknown`` reasons) refuses it.

    ``facts``: ``pause_id``; ``verify_cards`` (ids of every unfinished Verify Card) and ``own`` (those this resume
    run created, never archived); ``held`` (ids of held non-Verification Cards); ``blocked`` (``card_id``,
    ``block_reason`` of blocked non-Verification Cards); ``builds`` (`newest_builds` with ``card_id``, ``repo``,
    ``branch`` / ``pr_number``, ``base_branch``, ``unit``, ``recorded_head``, ``completed_at`` and, only when
    `needs_live_head`, ``live_head``); ``completed`` (``repo``, target, ``unit``, ``head_sha`` of each round whose
    `round_card_ids` are all ``done``); ``landed``; ``restacks``; ``mv_failed`` (``head_sha``, ``unit``);
    ``pending_decisions``. A Unit is due at its recorded head unless it landed or a completed round exists there.
    Resume approves nothing: pending decisions are only reported.
    """
    own, reason = set(facts.get("own") or ()), invalidated_reason(facts.get("pause_id"))
    stopped = [c["card_id"] for c in facts.get("blocked") or ()
               if str(c.get("block_reason") or "").startswith(PAUSE_BLOCK_PREFIX)]
    plan: dict[str, Any] = {
        "invalidated": [{"card_id": c, "reason": reason} for c in facts.get("verify_cards") or () if c not in own],
        "released": list(facts.get("held") or ()), "start": [], "unknown": [], "next_steps": [], "unblock": stopped}
    _plan_builds(facts, plan)
    plan["pending_decisions"] = _pending(facts.get("pending_decisions"), plan)
    plan["state_unknown"] = bool(plan["unknown"])
    return plan


def _pending(pending: Any, plan: dict[str, Any]) -> int:
    """The pending owner decisions to report (an unknown count refuses the resume); resume approves none."""
    if type(pending) is not int or pending < 0:
        plan["unknown"].append("the pending owner decisions cannot be counted")
        return 0
    if pending:
        plan["next_steps"].append(f"{pending} owner decision(s) are still waiting; resuming approved none of them.")
    return pending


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
    "FORGE_DECISIONS", "PAUSE_BLOCK_PREFIX", "PAUSE_WORKSTREAM_DECISION", "RESUME_WORKSTREAM_DECISION",
    "TERMINAL_STATUSES", "VERIFY_CARD_PHASES", "forge_operations", "invalidated_reason", "is_landed", "needs_live_head",
    "newest_builds", "pause_refusal", "pause_state", "recorded_head", "resume_plan", "resumed_pause_id",
    "round_card_ids", "verification_key",
]
