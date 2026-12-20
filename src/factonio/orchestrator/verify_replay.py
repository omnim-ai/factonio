"""Verify round admission: replay the governing round of a Verify request, or supersede the queued rounds a fresh
one replaces. The decision is `verification.round_replay.select_round`; this shell gathers the request, the scoped
unwindowed ``spawn_verify`` history and the board state of every Card it names, under the caller's board spawn lock.
"""

from __future__ import annotations

import hashlib
import sqlite3
from typing import Any, Callable, Mapping, Optional, Sequence

from ..config.config import PLUGIN_ID
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN,
    CardStateUnknown,
    open_board,
    open_board_ro,
    preflight_card_creation,
)
from ..trail import query_decisions_by_name
from ..verification.pause import verification_key
from ..verification.round_replay import (
    card_state,
    classify,
    matches,
    recorded_rigor,
    request_roster,
    select_round,
    specialist_key,
)
from .common import facade, mapping_or_empty
from .mechanical_verify import mv_spawned
from .run_documents import linked_documents

CREATE_FRESH: dict[str, Any] = {"action": "create", "supersede": []}
SUPERSEDED_NOTE = (
    "Superseded before any lane started: Verify round {decision} replaces it for the same Change and head.")


def replay_request(ctx: Mapping[str, Any], panel: Optional[Mapping[str, Any]], receipt: Optional[Mapping[str, Any]],
                   plan: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """The request's identity and review requirements, after aliases, default rigor and the head are resolved."""
    target = ctx["target_info"]
    fact = {"repo": ctx["slug"], "pr_number": ctx["pr"], "branch": target["branch"], "unit": ctx.get("unit")}
    reviewers = [] if plan is None else [e["reviewer"]["id"] for e in plan["entries"]]
    return {
        "key": verification_key(fact, target["head_sha"]),
        "review_base": ctx.get("review_base"),
        "impl_card_id": ctx.get("impl_card_id"),
        "rigor": "high" if panel is not None else "standard",
        "panel": request_roster(panel["entries"]) if panel is not None else None,
        "behavior": "full" if receipt is None else "mechanical_only",
        "specialists": None if plan is None else specialist_key(plan["policy_revision"], reviewers),
        "contract_sha256": ctx.get("contract_sha256"),
        "zero_scope": bool(ctx.get("zero_scope")),
    }


def contract_sha256(ctx: Mapping[str, Any]) -> Optional[str]:
    """One digest of the documents a full round links (Specification, selected Acceptance Contract): an amended
    contract is a changed review requirement. ``None`` when one cannot be read (then it is not compared)."""
    digest = hashlib.sha256()
    try:
        for path, _ in linked_documents(ctx, behavior=True):
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    except OSError:
        return None
    return digest.hexdigest()


def _board_cards(board: Optional[str], workstream: str, ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Every named Card of ``workstream`` on this board, archived ones included (another Workstream's are absent)."""
    if not ids:
        return {}
    marks = ", ".join("?" for _ in ids)
    with open_board_ro(board) as conn:
        rows = conn.execute(f"SELECT id, status, claim_lock, started_at FROM tasks WHERE id IN ({marks}) "
                            f"AND {KANBAN_WORKSTREAM_COLUMN} = ?", (*ids, workstream)).fetchall()
    return {str(r["id"]): dict(r) for r in rows}


def admission(ctx: Mapping[str, Any], panel: Optional[Mapping[str, Any]], receipt: Optional[Mapping[str, Any]],
              plan: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """`select_round` for this request, read under the caller's board lock. The owner's resume (``resume_of``) and an
    unpinned target always create; an unreadable Trail or board is ``state_unknown`` (never a fresh round on missing
    evidence)."""
    request = replay_request(ctx, panel, receipt, plan)
    if ctx.get("resume_of") is not None or request["key"] is None:
        return CREATE_FRESH
    try:
        rows = [r for r in query_decisions_by_name("spawn_verify", workstream=ctx["workstream"]) if matches(request, r)]
        named = list(dict.fromkeys(i for r in rows for i in classify(r, {})["card_ids"]))
        cards = _board_cards(ctx["board"], ctx["workstream"], named)
    except (sqlite3.Error, OSError) as exc:
        raise CardStateUnknown(f"this Change's recorded Verify rounds cannot be read ({exc})", ctx["workstream"]) from exc
    return select_round(request, [classify(r, cards) for r in rows]) if rows else CREATE_FRESH


def _panel_lane(lane: Mapping[str, Any]) -> dict[str, Any]:
    model = mapping_or_empty(lane.get("code_model"))
    return {"vendor": lane.get("vendor"), "provider": model.get("provider"), "model": model.get("model"),
            "label": lane.get("label"), "verify_code_task_id": lane.get("verify_code_task_id"),
            "verify_behavior_task_id": lane.get("verify_behavior_task_id"), "code_model": lane.get("code_model"),
            "behavior_model": lane.get("behavior_model"), "model_resolved": lane.get("code_model")}


def _panel(ev: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    if recorded_rigor(ev) != "high":
        return None
    return {"panel_id": ev.get("panel_id"), "vendors": list(ev.get("vendors") or []), "source": ev.get("panel_source"),
            "advisories": [], "lanes": [_panel_lane(lane) for lane in ev.get("panel_lanes") or []]}


def _specialists(ev: Mapping[str, Any]) -> dict[str, Any]:
    roster = ev.get("specialists")
    if not isinstance(roster, Mapping):
        return {}
    rows = [r for r in roster.get("reviewers") or [] if isinstance(r, Mapping)]
    public = {"policy_revision": roster.get("policy_revision"), "reviewers": [
        {"id": r.get("id"), "role": r.get("role"), "card_id": r.get("card_id"),
         "status": "pending" if r.get("card_id") else "not_started", "model": r.get("model"),
         **({"start_error": r["start_error"]} if r.get("start_error") else {})} for r in rows]}
    return {"specialists": public, "specialist_cards": [r["card_id"] for r in rows if r.get("card_id")]}


def _subscribed(ctx: Mapping[str, Any], ids: Sequence[str]) -> bool:
    """Completion wakes for the replaying session too; ``False`` when any subscription failed."""
    with open_board(ctx["board"]) as conn:
        return all([bool(facade().auto_subscribe_task(conn, i, session_id=ctx["session_id"])) for i in ids])


def _blackbox(ev: Mapping[str, Any]) -> dict[str, Any]:
    keys = ("blackbox_card_id", "blackbox_mode", "mechanical_checks_receipt")
    return {k: ev.get(k) for k in keys if k in ev}


def reused_result(ctx: Mapping[str, Any], base: Mapping[str, Any], rnd: Mapping[str, Any]) -> dict[str, Any]:
    """The replayed round as the original result reported it, plus ``round_reused: True``: no Card, row or Verdict
    is created, and every recorded state (queued, running or settled) stays as it is."""
    ev = rnd["evidence"]
    panel = _panel(ev)
    lanes = panel["lanes"] if panel is not None else [ev]
    built_in = [lane.get(k) for lane in lanes for k in ("verify_code_task_id", "verify_behavior_task_id")]
    specialists = _specialists(ev)
    return {
        **base,
        "rigor": recorded_rigor(ev),
        "verify_code_task_id": ev.get("verify_code_task_id"),
        "verify_behavior_task_id": ev.get("verify_behavior_task_id"),
        "code_model": ev.get("code_model"),
        "behavior_model": ev.get("behavior_model"),
        "panel": panel,
        **_blackbox(ev),
        **({"verification_mode": ev["verification_mode"]} if isinstance(ev.get("verification_mode"), Mapping) else {}),
        **specialists,
        "subscribed": _subscribed(ctx, [*(i for i in built_in if i), *specialists.get("specialist_cards", [])]),
        "spawned_cards": [i for i in built_in if i],
        "spawn_verify_decision_id": rnd["decision_id"],
        **({"mechanical_verify_decision_id": ev["mechanical_verify_decision_id"]}
           if ev.get("mechanical_verify_decision_id") else {}),
        "round_reused": True,
    }


def _never_signal(pid: int, sig: int) -> None:
    """Superseding never terminates a worker: a lane claimed after the last check keeps running."""


def supersede(ctx: Mapping[str, Any], rounds: Sequence[Mapping[str, Any]], decision: Any) -> list[str]:
    """Archive every still-queued Card of the replaced ``rounds`` after the replacing round committed; a Card
    claimed meanwhile is left running. shortcut: Hermes offers no conditional archive that composes with the
    round's transaction, so a claim landing between the check and the archive keeps that one lane running beside
    the new governing round; upgrade once Hermes archives on an expected status."""
    from hermes_cli import kanban_db

    retired: list[str] = []
    with open_board(ctx["board"]) as conn:
        for card_id in (i for rnd in rounds for i in rnd["card_ids"]):
            task = kanban_db.get_task(conn, card_id)
            state = None if task is None else card_state(
                {"status": task.status, "claim_lock": task.claim_lock, "started_at": task.started_at})
            if state != "queued":
                continue
            kanban_db.add_comment(conn, card_id, PLUGIN_ID, SUPERSEDED_NOTE.format(decision=decision))
            if kanban_db.archive_task(conn, card_id, signal_fn=_never_signal):
                retired.append(card_id)
    return retired


def _round_evidence(ctx: Mapping[str, Any], mode: Any, supersedes: list[Any]) -> dict[str, Any]:
    """What the new ``spawn_verify`` row adds so later requests can match it: review base, linked-document digest,
    zero hidden scenarios, the original mode and the rounds it supersedes."""
    out = {"review_base": ctx.get("review_base"), "contract_sha256": ctx.get("contract_sha256"),
           "zero_scope": True if ctx.get("zero_scope") else None, "verification_mode": mode,
           "supersedes": supersedes or None}
    return {k: v for k, v in out.items() if v}


def admit_round(ctx: dict[str, Any], gate: dict[str, Any], panel: Optional[Mapping[str, Any]],
                receipt: Optional[Mapping[str, Any]], plan: Optional[Mapping[str, Any]], *,
                base: Mapping[str, Any], spawn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Under the board spawn lock, after every gate: replay the governing round (`admission`), refuse a conflicting
    one (``ValueError`` with its reason), or ``spawn`` the round and then archive the queued rounds it supersedes."""
    ctx["contract_sha256"] = contract_sha256(ctx)
    admit = admission(ctx, panel, receipt, plan)
    if admit["action"] == "refuse":
        raise ValueError(admit["reason"])
    if admit["action"] == "reuse":
        preflight_card_creation(ctx["workstream"], ctx["board"])  # a paused or closed Workstream replays nothing
        reused = reused_result(ctx, base, admit["round"])
        original = reused.get("mechanical_verify_decision_id")
        return {**mv_spawned(reused, gate), **({"mechanical_verify_decision_id": original} if original else {})}
    ctx["round_evidence"] = _round_evidence(ctx, base.get("verification_mode"),
                                            [r["decision_id"] for r in admit["supersede"]])
    res = spawn()
    if admit["supersede"]:
        res["superseded_cards"] = supersede(ctx, admit["supersede"], ctx.get("spawn_decision"))
    return mv_spawned(res, gate)
