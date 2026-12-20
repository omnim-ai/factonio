"""Pure Core: which recorded Verify round an ordinary Verify request replays, replaces or conflicts with (zero I/O).

A round is one ``spawn_verify`` row plus the board state of every Card it names. A request replays the newest live
round of the same identity (`verification_key`, review base, Build) that covers it: a valid high-rigor panel covers
standard, never the reverse, and the earned Code Check-only result never covers a full Behavior Check. A request
no live round covers creates a fresh round, superseding every wholly queued conflicting round and leaving settled
ones untouched; an unreadable, partial or already started conflicting round refuses instead. The shell is
`orchestrator.verify_replay`.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from ..foundation.vocabulary import BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY
from .pause import round_lane_ids, verification_key

QUEUED_STATUSES = frozenset({"todo", "ready"})


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def card_state(card: Optional[Mapping[str, Any]]) -> str:
    """``absent`` (not on this board or Workstream), ``archived``, ``done``, ``queued`` (never claimed or started)
    or ``active``."""
    if card is None:
        return "absent"
    status = card.get("status")
    if status in ("archived", "done"):
        return str(status)
    unstarted = not card.get("claim_lock") and not card.get("started_at")
    return "queued" if status in QUEUED_STATUSES and unstarted else "active"


def round_state(ids: Sequence[str], cards: Mapping[str, Mapping[str, Any]]) -> str:
    """``unreadable`` (names no Card), ``absent`` (none on this board: foreign or never committed), ``retired``
    (every Card archived or absent), ``partial`` (some Cards live, others gone), else ``settled`` / ``queued`` /
    ``active`` for every Card done / every Card queued / anything else."""
    if not ids:
        return "unreadable"
    states = [card_state(cards.get(i)) for i in ids]
    live = [s for s in states if s not in ("absent", "archived")]
    if not live:
        return "absent" if all(s == "absent" for s in states) else "retired"
    if len(live) < len(states):
        return "partial"
    if all(s == "done" for s in live):
        return "settled"
    return "queued" if all(s == "queued" for s in live) else "active"


def panel_roster(lanes: Any) -> Optional[tuple[tuple[Any, ...], ...]]:
    """A recorded ``panel_lanes`` roster as comparable members ``(label, model, provider, effort)``."""
    if not isinstance(lanes, list) or not all(isinstance(lane, Mapping) for lane in lanes):
        return None
    models = [_map(lane.get("code_model")) for lane in lanes]
    return tuple((lane.get("label"), m.get("model"), m.get("provider") or None, m.get("reasoning_effort"))
                 for lane, m in zip(lanes, models, strict=True))


def request_roster(entries: Sequence[Mapping[str, Any]]) -> tuple[tuple[Any, ...], ...]:
    """A resolved Verification Panel's members, comparable with `panel_roster`."""
    return tuple((e.get("label"), e.get("model"), e.get("provider") or None, e.get("reasoning_effort"))
                 for e in entries)


def specialist_key(policy_revision: Any, reviewer_ids: Sequence[Any]) -> tuple[Any, tuple[Any, ...]]:
    return (policy_revision, tuple(reviewer_ids))


def recorded_specialists(evidence: Mapping[str, Any]) -> Optional[tuple[Any, tuple[Any, ...]]]:
    roster = evidence.get("specialists")
    if not isinstance(roster, Mapping):
        return None
    reviewers = roster.get("reviewers")
    return specialist_key(roster.get("policy_revision"),
                          [r.get("id") for r in reviewers if isinstance(r, Mapping)] if isinstance(reviewers, list) else [])


def recorded_rigor(evidence: Mapping[str, Any]) -> str:
    rigor = evidence.get("rigor")
    if rigor in ("standard", "high"):
        return str(rigor)
    return "high" if evidence.get("panel_lanes") is not None else "standard"


def _same_build(request: Mapping[str, Any], row: Mapping[str, Any]) -> bool:
    """A different Build of the same head (a Retry) never inherits a round."""
    want, got = request.get("impl_card_id"), row.get("card_id")
    return not (want and got and want != got)


def _same_base(request: Mapping[str, Any], evidence: Mapping[str, Any]) -> bool:
    recorded = evidence.get("review_base") or evidence.get("base_branch")
    return recorded is None or request.get("review_base") is None or recorded == request["review_base"]


def matches(request: Mapping[str, Any], row: Mapping[str, Any]) -> bool:
    """Whether ``row`` (a ``spawn_verify`` decision) is a round of the request's identity: repository, target kind
    and target, Unit, full head (case-insensitive), review base and Build."""
    ev = _map(row.get("evidence"))
    fact = {"repo": str(row.get("repo_slug") or ""), "pr_number": ev.get("pr_number"), "branch": ev.get("branch"),
            "unit": ev.get("unit")}
    key = verification_key(fact, ev.get("head_sha"))
    return key is not None and key == request["key"] and _same_base(request, ev) and _same_build(request, row)


def same_obligations(request: Mapping[str, Any], evidence: Mapping[str, Any]) -> bool:
    """The round reviewed the same linked documents (digest, when both are known) and specialist policy, and a round
    run with zero hidden scenarios never covers a request that now has some."""
    recorded = evidence.get("contract_sha256")
    if recorded and request.get("contract_sha256") and recorded != request["contract_sha256"]:
        return False
    if evidence.get("zero_scope") is True and not request.get("zero_scope"):
        return False
    return recorded_specialists(evidence) == request["specialists"]


def covers(request: Mapping[str, Any], evidence: Mapping[str, Any]) -> bool:
    """Whether a recorded round satisfies the request: high covers standard (and high with the same roster), and
    the round carries the same obligations (`same_obligations`); a Code Check-only round never covers a full
    Behavior Check."""
    rigor = recorded_rigor(evidence)
    if rigor == "high":
        if request["rigor"] == "high" and panel_roster(evidence.get("panel_lanes")) != request["panel"]:
            return False
    elif request["rigor"] == "high":
        return False
    elif evidence.get("blackbox_mode") in BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY and request["behavior"] == "full":
        return False
    return same_obligations(request, evidence)


def classify(row: Mapping[str, Any], cards: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    ev = _map(row.get("evidence"))
    ids = round_lane_ids(ev)
    return {"decision_id": row.get("id"), "evidence": ev, "card_ids": ids, "state": round_state(ids, cards)}


def _refusal(why: str, rnd: Mapping[str, Any]) -> dict[str, Any]:
    return {"action": "refuse", "round": rnd,
            "reason": f"Verify round {rnd['decision_id']} for this Change and head {why}; no new round was "
                      "started. Let it finish (or record a Retry or a new head), then run Verify again."}


def select_round(request: Mapping[str, Any], rounds: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """``{"action": "reuse", "round"}``, ``{"action": "create", "supersede": [rounds]}`` or ``{"action":
    "refuse", "reason", "round"}`` for ``request`` over its identity's classified ``rounds`` (`classify`, newest
    first). Absent and retired rounds are history, never the governing round."""
    live = [r for r in rounds if r["state"] not in ("absent", "retired")]
    for rnd in live:
        if rnd["state"] in ("unreadable", "partial"):
            return _refusal("is unreadable or only partly on the board", rnd)
    covering = [r for r in live if covers(request, r["evidence"])]
    if covering:
        high = [r for r in covering if recorded_rigor(r["evidence"]) == "high"]
        return {"action": "reuse", "round": (high or covering)[0]}
    conflicts = [r for r in live if r["state"] != "settled"]
    for rnd in conflicts:
        if rnd["state"] == "active":
            return _refusal("is already claimed or running and cannot be replaced safely", rnd)
        if request["rigor"] == "standard" and recorded_rigor(rnd["evidence"]) == "high":
            return _refusal("is a high-rigor panel a standard request never replaces (request --rigor high)", rnd)
    return {"action": "create", "supersede": conflicts}
