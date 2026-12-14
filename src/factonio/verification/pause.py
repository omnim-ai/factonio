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


RESUME_INCOMPLETE = "Resume incomplete"


def pause_status(row: Optional[Mapping[str, Any]], hold_open: bool) -> Optional[str]:
    """``Paused`` while the newest pause / resume ``row`` is a pause; `RESUME_INCOMPLETE` while it is a resume whose
    hold Card is still open (``hold_open``: the owner's resume has not finished); else ``None``."""
    if row is None:
        return None
    if pause_state([row])["paused"]:
        return "Paused"
    return RESUME_INCOMPLETE if hold_open else None


def gate_refusal(workstream: str, row: Optional[Mapping[str, Any]], *, hold_open: bool, action: str,
                 resume_of: Any = None) -> Optional[str]:
    """The refusal for ``action`` while ``workstream`` is paused or its resume is incomplete, else ``None``. Only the
    unfinished resume's own finish (``resume_of``: its decision id) passes an incomplete resume, never a pause."""
    status = pause_status(row, hold_open)
    if status is None or row is None:
        return None
    if status == "Paused":
        return pause_refusal(workstream, row.get("id"), action)
    if resume_of is not None and str(resume_of) == str(row.get("id")):
        return None
    return (f"Workstream {workstream!r} has an incomplete resume (decision {row.get('id')}): {action} is refused "
            f"until the owner runs `hermes factonio resume {workstream}` again.")


def round_card_ids(evidence: Mapping[str, Any]) -> Optional[list[str]]:
    """Every Card a recorded Verification round (``spawn_verify`` evidence) requires: the Code Check, the Behavior
    Check unless a Mechanical Checks receipt replaced it, and both Cards of every Panel lane; ``None`` when one is
    missing (a partial round never counts as started)."""
    lanes = evidence.get("panel_lanes")
    if isinstance(lanes, list) and lanes:
        pairs = [(lane.get("verify_code_task_id"), lane.get("verify_behavior_task_id"))
                 for lane in lanes if isinstance(lane, Mapping)]
        ids = [i for pair in pairs for i in pair] if len(pairs) == len(lanes) else [None]
    else:
        ids = [evidence.get("verify_code_task_id")]
        if evidence.get("blackbox_mode") != "mechanical_only":
            ids.append(evidence.get("verify_behavior_task_id"))
    return [str(i) for i in ids] if all(isinstance(i, str) and i for i in ids) else None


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


def verification_key(fact: Mapping[str, Any], head: Any) -> Optional[tuple[Any, ...]]:
    """The identity a Verification run is de-duplicated on: ``(repo, target kind, target, unit, head)``, ``None``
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


def _verified_keys(verified: Any) -> frozenset[tuple[Any, ...]]:
    return frozenset(k for k in (verification_key(v, v.get("head_sha")) for v in verified or ()) if k is not None)


def _missing_verification(build: Mapping[str, Any], verified: frozenset[tuple[Any, ...]]) -> tuple[str, Optional[str]]:
    """``(start | skip | unknown | no_target, reason)`` for one Build that finished during the pause."""
    if not build.get("branch") and build.get("pr_number") is None:
        return "no_target", None
    current = _head(build.get("current_head"))
    if current is None:
        return "unknown", f"the branch head of finished build {build.get('card_id')} cannot be resolved"
    return ("skip", None) if verification_key(build, current) in verified else ("start", None)


def _plan_held(held: Sequence[Mapping[str, Any]], plan: dict[str, Any]) -> None:
    for card in held:
        verdict, reason = _held_verdict(card)
        if verdict == "unknown":
            plan["unknown"].append(reason)
        elif verdict == "invalidate":
            plan["invalidated"].append({"card_id": card["card_id"], "reason": reason})
        else:
            plan["released"].append(card["card_id"])


def _plan_builds(builds: Sequence[Mapping[str, Any]], verified: frozenset[tuple[Any, ...]], plan: dict[str, Any]
                 ) -> None:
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
    ``verified`` (``repo``, ``branch`` / ``pr_number``, ``unit``, ``head_sha`` of each round whose `round_card_ids`
    are all live), ``blocked`` (``card_id``, ``block_reason``) and ``pending_decisions``. Resume approves nothing:
    pending decisions are only reported.
    """
    plan: dict[str, Any] = {"released": [], "invalidated": [], "start": [], "unblock": [], "unknown": [],
                            "next_steps": []}
    if facts.get("readable") is not True:
        plan["unknown"].append(str(facts.get("unreadable") or "the board, Trail or registry cannot be read"))
    _plan_held(facts.get("held") or (), plan)
    _plan_builds(facts.get("finished_builds") or (), _verified_keys(facts.get("verified")), plan)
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


def _recovery_verdict(item: Mapping[str, Any], done: set[Any], heads: Mapping[str, Any],
                      verified: frozenset[tuple[Any, ...]]) -> tuple[str, Optional[str]]:
    """``(start | retry | gone | stale | verified, note)`` for one outstanding planned start."""
    card, planned = item.get("card_id"), _head(item.get("head_sha"))
    if card not in done:
        return "gone", f"Build {card} is no longer done; its Verification was not started."
    live = _head(heads.get(str(card)))
    if planned is not None and live is None:
        return "retry", f"The branch head of build {card} cannot be resolved now; run resume again to retry."
    if planned is None or live != planned:
        return "stale", (f"Build {card} no longer has head {item.get('head_sha')}; no Verification ran for that "
                         "stale commit.")
    return ("verified", None) if verification_key(item, planned) in verified else ("start", None)


def recovery_starts(items: Sequence[Mapping[str, Any]], facts: Mapping[str, Any]
                    ) -> tuple[list[dict[str, Any]], list[dict[str, str]], list[str]]:
    """Which planned Verification starts (``items``: a resume row's ``to_start``) still run, revalidated against live
    ``facts``: ``still_resumed`` (that resume row is still the newest), ``attempted`` (Build Card ids whose start
    this resume already settled), ``done_builds`` (Build Card ids still done), ``live_heads`` (``card_id`` ->
    current branch head) and ``verified``. ``(start, settled, notes)``: ``settled`` (``card_id``, ``outcome``
    ``gone`` / ``stale`` / ``verified``) never runs again; an item whose head cannot be resolved stays outstanding
    (neither started nor settled); one already settled is skipped silently."""
    if facts.get("still_resumed") is not True:
        return [], [], ["The workstream was paused again; its earlier resume starts nothing."] if items else []
    verified, done = _verified_keys(facts.get("verified")), set(facts.get("done_builds") or ())
    attempted = set(facts.get("attempted") or ())
    heads: Mapping[str, Any] = facts.get("live_heads") or {}
    start: list[dict[str, Any]] = []
    settled: list[dict[str, str]] = []
    notes: list[str] = []
    for item in items:
        if item.get("card_id") in attempted:
            continue
        verdict, note = _recovery_verdict(item, done, heads, verified)
        if note:
            notes.append(note)
        if verdict == "start":
            start.append(dict(item))
        elif verdict != "retry":
            settled.append({"card_id": str(item.get("card_id")), "outcome": verdict})
    return start, settled, notes


def start_outcome(result: Mapping[str, Any]) -> str:
    """``started`` | ``refused`` | ``retry`` for one `spawn_verification_pair` result: only created Cards count as
    started; a failed Mechanical Verification at that head is final (never bypassed, never retried); any other
    refusal (CI or checks still pending) creates nothing and stays outstanding."""
    if result.get("ok") is True:
        return "started"
    return "refused" if result.get("mechanical_verify_status") == "fail" else "retry"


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
    "RESUME_INCOMPLETE", "RESUME_WORKSTREAM_DECISION", "TERMINAL_STATUSES", "forge_operations", "gate_refusal",
    "pause_refusal", "pause_state", "pause_status", "recovery_starts", "resume_plan", "round_card_ids",
    "start_outcome", "verification_key",
]
