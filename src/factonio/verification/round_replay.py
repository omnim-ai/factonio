"""Pure Core: which recorded Verify round an ordinary Verify request replays, replaces or conflicts with (zero I/O).

A round is one ``spawn_verify`` row plus the board facts of every Card it names. A row is a round of the request
when it names the same `verification_key`, the same review base (a legacy Change row's base comes from its linked
Mechanical Verification receipt; unknown is never equal) and the same Build (an unbound row binds a requested Build
only when that Build completed before the round's Cards existed). A request replays the newest governing round that
covers it: complete (`round_card_ids`), every Card bound to its recorded role, target, Unit, head and panel, and
carrying the same obligations. A valid high-rigor panel covers standard, never the reverse; a Code Check-only round
never covers a full Behavior Check. A round a newer live round supersedes is history. A request no governing round
covers creates a fresh round, superseding every wholly queued conflicting round; a broken, already started or
higher-rigor conflicting round refuses instead. The shell is `orchestrator.verify_replay`.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from ..foundation.vocabulary import BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY, MECHANICAL_VERIFY_DECISION
from .panel_parts.stamps import BEHAVIOR_TASK_KEYS, CODE_TASK_KEYS, evidence_id
from .pause import round_card_ids, round_lane_ids, verification_key

QUEUED_STATUSES = frozenset({"todo", "ready"})
HISTORY = frozenset({"absent", "retired"})
BROKEN = {
    "unreadable": "names no Card",
    "malformed": "has an incomplete, duplicated or malformed roster (a required lane or reviewer never started)",
    "partial": "is only partly on the board",
    "contradictory": "names a Card whose role, target, Unit, head or panel contradicts its roster",
    "base_unknown": "has a review base its linked Mechanical Verification receipt does not establish",
}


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


def expected_roles(evidence: Mapping[str, Any]) -> Optional[dict[str, str]]:
    """``{card id: phase}`` of every Card the round requires (`round_card_ids`: Code / Behavior Check of every lane,
    every required reviewer), ``None`` when the roster is incomplete, duplicated or malformed."""
    ids = round_card_ids(evidence)
    if ids is None:
        return None
    lanes = evidence["panel_lanes"] if evidence.get("panel_lanes") is not None else [evidence]
    roles: dict[str, str] = {}
    for lane in lanes:
        roles[str(evidence_id(lane, CODE_TASK_KEYS))] = "verify-code"
        behavior = evidence_id(lane, BEHAVIOR_TASK_KEYS)
        if behavior is not None:
            roles[str(behavior)] = "verify-behavior"
    roles.update({i: "verify-specialist" for i in ids if i not in roles})
    return roles if set(roles) == set(ids) else None


def card_bound(card: Mapping[str, Any], role: str, request: Mapping[str, Any], panel_id: Any) -> bool:
    """Whether a board Card is the recorded ``role`` of this request's round: its phase, target, head pin, Unit and
    (a built-in lane) panel tag."""
    same_panel = role == "verify-specialist" or card.get("panel_id") == panel_id
    return (card.get("phase") == role and card.get("target") == request["target"]
            and card.get("head") == request["head"] and card.get("unit") == request.get("unit") and same_panel)


def _progress(states: Sequence[str]) -> str:
    if all(s == "done" for s in states):
        return "settled"
    return "queued" if all(s == "queued" for s in states) else "active"


def round_state(evidence: Mapping[str, Any], cards: Mapping[str, Mapping[str, Any]], request: Mapping[str, Any]
                ) -> str:
    """``unreadable`` (names no Card), ``absent`` (none on this board: foreign or never committed), ``retired`` (every
    Card archived or absent), ``malformed`` (`expected_roles` refuses its roster), ``partial`` (some Cards live,
    others gone), ``contradictory`` (a Card is not `card_bound`), else ``settled`` / ``queued`` / ``active``."""
    named = round_lane_ids(evidence)
    if not named:
        return "unreadable"
    states = {i: card_state(cards.get(i)) for i in named}
    if all(s in ("absent", "archived") for s in states.values()):
        return "absent" if all(s == "absent" for s in states.values()) else "retired"
    roles = expected_roles(evidence)
    if roles is None:
        return "malformed"
    if any(s in ("absent", "archived") for s in states.values()):
        return "partial"
    if not all(card_bound(cards[i], role, request, evidence.get("panel_id")) for i, role in roles.items()):
        return "contradictory"
    return _progress(list(states.values()))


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


def latest_repair(rows: Sequence[Mapping[str, Any]], unit: Optional[str]) -> Optional[str]:
    """The newest ``ts`` of a ``verification_fix`` row (a scenario or verification repair) of ``unit``, if any."""
    stamps = [str(r["ts"]) for r in rows if _map(r.get("evidence")).get("unit") == unit and isinstance(r.get("ts"), str)]
    return max(stamps, default=None)


def legacy_receipt_id(evidence: Mapping[str, Any]) -> Optional[str]:
    """The receipt a Change row recorded without ``review_base`` resolves its base from, if it names one."""
    receipt = evidence.get("mechanical_verify_decision_id")
    legacy = "review_base" not in evidence and evidence.get("pr_number") is not None
    return receipt if legacy and isinstance(receipt, str) and receipt else None


def recorded_base(evidence: Mapping[str, Any], receipt: Optional[Mapping[str, Any]]) -> tuple[bool, Any]:
    """``(known, base)`` of a row: its ``review_base``, a local branch's own base, else (a legacy Change row) the
    ``base_branch`` of its linked receipt when that receipt is a Mechanical Verification of the same Change, Unit
    and head; ``(False, None)`` otherwise."""
    if "review_base" in evidence:
        return True, evidence["review_base"]
    if evidence.get("pr_number") is None:
        return True, evidence.get("base_branch")
    rec = _map(_map(receipt).get("evidence")) if _map(receipt).get("decision") == MECHANICAL_VERIFY_DECISION else {}
    base = rec.get("base_branch")
    bound = (rec.get("pr_number") == evidence.get("pr_number") and rec.get("unit") == evidence.get("unit")
             and str(rec.get("head_sha") or "").lower() == str(evidence.get("head_sha") or "").lower())
    return (True, base) if bound and isinstance(base, str) and base.strip() else (False, None)


def same_build(request: Mapping[str, Any], row: Mapping[str, Any], created_seq: Optional[int],
               build_done_seq: Optional[int]) -> bool:
    """A row bound to another Build never matches; an unbound row matches a requested Build only when that Build's
    completion (board event ``build_done_seq``) precedes the creation of the round's first Card (``created_seq``)."""
    want, got = request.get("impl_card_id") or None, row.get("card_id") or None
    if want is None or want == got:
        return True
    if got is not None or build_done_seq is None or created_seq is None:
        return False
    return build_done_seq < created_seq


def matches(request: Mapping[str, Any], row: Mapping[str, Any]) -> bool:
    """Whether ``row`` (a ``spawn_verify`` decision) names the request's repository, target kind and target, Unit
    and full head (case-insensitive)."""
    ev = _map(row.get("evidence"))
    fact = {"repo": str(row.get("repo_slug") or ""), "pr_number": ev.get("pr_number"), "branch": ev.get("branch"),
            "unit": ev.get("unit")}
    key = verification_key(fact, ev.get("head_sha"))
    return key is not None and key == request["key"]


def _created_seq(named: Sequence[str], cards: Mapping[str, Mapping[str, Any]]) -> Optional[int]:
    seqs = [cards[i]["created_seq"] for i in named if isinstance(cards.get(i, {}).get("created_seq"), int)]
    return min(seqs, default=None)


def classify(row: Mapping[str, Any], facts: Mapping[str, Any], request: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The round of a `matches` row (``None`` when its Build or review base makes it another identity). ``facts``:
    ``cards`` (board facts by id), ``receipts`` (legacy receipt rows by id) and ``build_done_seq``."""
    ev, cards = _map(row.get("evidence")), facts["cards"]
    named = round_lane_ids(ev)
    if not same_build(request, row, _created_seq(named, cards), facts.get("build_done_seq")):
        return None
    known, base = recorded_base(ev, facts["receipts"].get(legacy_receipt_id(ev) or ""))
    if known and base != request.get("review_base"):
        return None
    state = round_state(ev, cards, request)
    if not known and state not in HISTORY:
        state = "base_unknown"
    return {"decision_id": row.get("id"), "ts": row.get("ts"), "evidence": ev, "card_ids": named, "state": state}


def same_obligations(request: Mapping[str, Any], rnd: Mapping[str, Any]) -> bool:
    """The round reviewed the same linked documents (a digest unknown on either side is no match), the same specialist
    policy and, after a scenario repair (``repaired_at``), was admitted after it; a round run with zero hidden
    scenarios never covers a request that now has some."""
    evidence = rnd["evidence"]
    if evidence.get("contract_sha256") is None or evidence.get("contract_sha256") != request.get("contract_sha256"):
        return False
    if evidence.get("zero_scope") is True and not request.get("zero_scope"):
        return False
    repaired = request.get("repaired_at")
    if repaired is not None and not (isinstance(rnd.get("ts"), str) and rnd["ts"] > repaired):
        return False
    return recorded_specialists(evidence) == request["specialists"]


def covers(request: Mapping[str, Any], rnd: Mapping[str, Any]) -> bool:
    """Whether a recorded round satisfies the request: high covers standard (and high with the same roster), and
    the round carries the same obligations (`same_obligations`); a Code Check-only round never covers a full
    Behavior Check."""
    evidence = rnd["evidence"]
    rigor = recorded_rigor(evidence)
    if rigor == "high":
        if request["rigor"] == "high" and panel_roster(evidence.get("panel_lanes")) != request["panel"]:
            return False
    elif request["rigor"] == "high":
        return False
    elif evidence.get("blackbox_mode") in BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY and request["behavior"] == "full":
        return False
    return same_obligations(request, rnd)


def refusal_reason(why: str, decision_id: Any) -> str:
    return (f"Verify round {decision_id} for this Change and head {why}; no new round was started. Let it finish or "
            "archive its Cards (or record a Retry or a new head), then run Verify again.")


def _refusal(why: str, rnd: Mapping[str, Any]) -> dict[str, Any]:
    return {"action": "refuse", "round": rnd, "reason": refusal_reason(why, rnd["decision_id"])}


def superseded(rounds: Sequence[Mapping[str, Any]]) -> set[str]:
    """The decision ids a live (not absent or retired) round's ``supersedes`` names: history, never governing."""
    out: set[str] = set()
    for rnd in (r for r in rounds if r["state"] not in HISTORY):
        named = rnd["evidence"].get("supersedes")
        out.update(i for i in (named if isinstance(named, list) else []) if isinstance(i, str))
    return out


def select_round(request: Mapping[str, Any], rounds: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """``{"action": "reuse", "round"}``, ``{"action": "create", "supersede": [rounds]}`` or ``{"action":
    "refuse", "reason", "round"}`` for ``request`` over its identity's classified ``rounds`` (`classify`, newest
    first). Absent, retired and superseded rounds are history, never the governing round."""
    replaced = superseded(rounds)
    live = [r for r in rounds if r["state"] not in HISTORY and r["decision_id"] not in replaced]
    broken = next((r for r in live if r["state"] in BROKEN), None)
    if broken is not None:
        return _refusal(BROKEN[broken["state"]], broken)
    covering = [r for r in live if covers(request, r)]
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
