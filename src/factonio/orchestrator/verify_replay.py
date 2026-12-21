"""Verify round admission: replay the governing round of a Verify request, or supersede the queued rounds a fresh
one replaces. The decision is `verification.round_replay.select_round`; this shell gathers the request, the scoped
unwindowed ``spawn_verify`` history, its receipts and repairs and the board facts of every Card it names, under the
caller's board spawn lock, and makes a supersession atomic for the dispatcher (`held`).
"""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Mapping, Optional, Sequence

from ..config.config import PLUGIN_ID
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN,
    CardStateUnknown,
    create_workstream_task,
    open_board,
    open_board_ro,
    preflight_card_creation,
)
from ..trail import get_decision, query_decisions_by_name
from ..verification.findings_ledger import VERIFICATION_FIX, card_target_head
from ..verification.panel import local_target_from_body, parse_unit_slug
from ..verification.panel_parts.stamps import card_header_block, classify_phase, parse_panel_tag
from ..verification.pause import round_lane_ids, verification_key
from ..verification.round_replay import (
    card_state,
    classify,
    latest_repair,
    legacy_receipt_id,
    matches,
    recorded_rigor,
    refusal_reason,
    request_roster,
    select_round,
    specialist_key,
)
from .common import facade, mapping_or_empty
from .mechanical_verify import mv_spawned
from .run_documents import linked_documents
from .specialists import roster_result

CREATE_FRESH: dict[str, Any] = {"action": "create", "supersede": []}
SUPERSEDED_NOTE = (
    "Superseded before any lane started: Verify round {decision} replaces it for the same Change and head.")
HOLD_BODY = (
    "Factonio holds the queued Cards of Verify round(s) {rounds} under this Card while a high-rigor round replaces "
    "them. Archive every Card under it before this one: archiving or completing it first releases them.")
_PR_LINE = "- Pull Request: `"


def replay_request(ctx: Mapping[str, Any], panel: Optional[Mapping[str, Any]], receipt: Optional[Mapping[str, Any]],
                   plan: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """The request's identity and review requirements, after aliases, default rigor and the head are resolved."""
    target = ctx["target_info"]
    fact = {"repo": ctx["slug"], "pr_number": ctx["pr"], "branch": target["branch"], "unit": ctx.get("unit")}
    reviewers = [] if plan is None else [e["reviewer"]["id"] for e in plan["entries"]]
    key = verification_key(fact, target["head_sha"])
    local = target["target_mode"] == "local"
    return {
        "key": key,
        "head": key[-1] if key is not None else None,
        "unit": ctx.get("unit"),
        "target": ("branch", target["branch"], target["base_branch"]) if local else ("pr", str(ctx["pr_ref"]).lower()),
        "review_base": ctx.get("review_base"),
        "impl_card_id": ctx.get("impl_card_id"),
        "rigor": "high" if panel is not None else "standard",
        "panel": request_roster(panel["entries"]) if panel is not None else None,
        "behavior": "full" if receipt is None else "mechanical_only",
        "specialists": None if plan is None else specialist_key(plan["policy_revision"], reviewers),
        "contract_sha256": ctx.get("contract_sha256"),
        "zero_scope": bool(ctx.get("zero_scope")),
    }


def contract_sha256(ctx: Mapping[str, Any]) -> str:
    """One digest of the documents a full round links (Specification, selected Acceptance Contract): an amended
    contract is a changed review requirement. A document that exists but cannot be read refuses (``ValueError``):
    whether an earlier round reviewed the same contract is then unknown."""
    digest = hashlib.sha256()
    for path, role in linked_documents(ctx, behavior=True):
        try:
            digest.update(hashlib.sha256(path.read_bytes()).digest())
        except OSError as exc:
            raise ValueError(f"Verify refused before creating any Card: the {role} `{path}` could not be read "
                             f"({exc.strerror or exc}), so whether an earlier round reviewed the same contract is "
                             "unknown. Make it readable, then run Verify again.") from exc
    return digest.hexdigest()


def _card_target(body: Any) -> Optional[tuple[Any, ...]]:
    """The target a Card's trusted header stamps: ``("branch", branch, base)`` or ``("pr", "<repo>#<n>")``."""
    local = local_target_from_body(body)
    if local is not None:
        return ("branch", local["branch"], local["base_branch"])
    lines = [ln.strip() for ln in card_header_block(body).splitlines() if ln.strip().startswith(_PR_LINE)]
    one = lines[0] if len(lines) == 1 and lines[0].endswith("`") else None
    return ("pr", one[len(_PR_LINE):-1].lower()) if one else None


def card_facts(task: Mapping[str, Any]) -> dict[str, Any]:
    """The board facts `round_replay.round_state` reads of one Card row."""
    body = task.get("body")
    tag = parse_panel_tag(body)
    return {"status": task.get("status"), "claim_lock": task.get("claim_lock"), "started_at": task.get("started_at"),
            "created_seq": task.get("created_seq"), "phase": classify_phase(dict(task)), "head": card_target_head(body),
            "unit": parse_unit_slug(body), "target": _card_target(body), "panel_id": tag["panel_id"] if tag else None}


def _board_cards(conn: sqlite3.Connection, workstream: str, ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Every named Card of ``workstream`` on this board, archived ones included (another Workstream's are absent)."""
    if not ids:
        return {}
    marks = ", ".join("?" for _ in ids)
    rows = conn.execute(
        "SELECT t.id, t.status, t.claim_lock, t.started_at, t.title, t.skills, t.body, (SELECT MIN(e.id) FROM "
        "task_events e WHERE e.task_id = t.id AND e.kind = 'created') AS created_seq FROM tasks t "
        f"WHERE t.id IN ({marks}) AND t.{KANBAN_WORKSTREAM_COLUMN} = ?", (*ids, workstream)).fetchall()
    return {str(r["id"]): card_facts(dict(r)) for r in rows}


def _build_done_seq(conn: sqlite3.Connection, workstream: str, build: Optional[str]) -> Optional[int]:
    """The board event that last completed the requested Build, ``None`` unless that Build is ``done``."""
    if not build:
        return None
    row = conn.execute(
        "SELECT (SELECT MAX(e.id) FROM task_events e WHERE e.task_id = t.id AND e.kind = 'completed') AS seq FROM "
        f"tasks t WHERE t.id = ? AND t.status = 'done' AND t.{KANBAN_WORKSTREAM_COLUMN} = ?", (build, workstream)
    ).fetchone()
    return int(row["seq"]) if row is not None and row["seq"] is not None else None


def _history(ctx: Mapping[str, Any], request: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The request's ``spawn_verify`` rows and the facts `round_replay.classify` reads; sets ``repaired_at``."""
    workstream = ctx["workstream"]
    rows = [r for r in query_decisions_by_name("spawn_verify", workstream=workstream) if matches(request, r)]
    request["repaired_at"] = latest_repair(query_decisions_by_name(VERIFICATION_FIX, workstream=workstream),
                                           request["unit"]) if rows else None
    evidence = [mapping_or_empty(r.get("evidence")) for r in rows]
    receipts = {i: get_decision(i) for i in (legacy_receipt_id(ev) for ev in evidence) if i}
    named = list(dict.fromkeys(i for ev in evidence for i in round_lane_ids(ev)))
    with open_board_ro(ctx["board"]) as conn:
        cards = _board_cards(conn, workstream, named)
        done = _build_done_seq(conn, workstream, request["impl_card_id"])
    return rows, {"cards": cards, "receipts": receipts, "build_done_seq": done}


def admission(ctx: Mapping[str, Any], panel: Optional[Mapping[str, Any]], receipt: Optional[Mapping[str, Any]],
              plan: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """`select_round` for this request, read under the caller's board lock. The owner's resume (``resume_of``) and an
    unpinned target always create; an unreadable Trail or board is ``state_unknown`` (never a fresh round on missing
    evidence)."""
    request = replay_request(ctx, panel, receipt, plan)
    if ctx.get("resume_of") is not None or request["key"] is None:
        return CREATE_FRESH
    try:
        rows, facts = _history(ctx, request)
    except (sqlite3.Error, OSError) as exc:
        raise CardStateUnknown(f"this Change's recorded Verify rounds cannot be read ({exc})", ctx["workstream"]) from exc
    rounds = [r for r in (classify(row, facts, request) for row in rows) if r is not None]
    return select_round(request, rounds) if rounds else CREATE_FRESH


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
    return roster_result(roster.get("policy_revision"), [r for r in roster.get("reviewers") or [] if isinstance(r, Mapping)])


def _subscribed(ctx: Mapping[str, Any], ids: Sequence[str]) -> bool:
    """Completion wakes for the replaying session too; ``False`` when any subscription failed."""
    with open_board(ctx["board"]) as conn:
        return all([bool(facade().auto_subscribe_task(conn, i, session_id=ctx["session_id"])) for i in ids])


def _blackbox(ev: Mapping[str, Any]) -> dict[str, Any]:
    keys = ("blackbox_card_id", "blackbox_mode", "mechanical_checks_receipt")
    return {k: ev.get(k) for k in keys if k in ev}


def reused_result(ctx: Mapping[str, Any], base: Mapping[str, Any], rnd: Mapping[str, Any],
                  gate: dict[str, Any]) -> dict[str, Any]:
    """The replayed round as the original result reported it, plus ``round_reused: True``: no Card, row or Verdict
    is created, and every recorded state (queued, running or settled) stays as it is."""
    ev = rnd["evidence"]
    original = ev.get("mechanical_verify_decision_id")
    res = mv_spawned({
        **base,
        "rigor": recorded_rigor(ev),
        "verify_code_task_id": ev.get("verify_code_task_id"),
        "verify_behavior_task_id": ev.get("verify_behavior_task_id"),
        "code_model": ev.get("code_model"),
        "behavior_model": ev.get("behavior_model"),
        "panel": _panel(ev),
        **_blackbox(ev),
        **({"verification_mode": ev["verification_mode"]} if isinstance(ev.get("verification_mode"), Mapping) else {}),
        **_specialists(ev),
        "spawn_verify_decision_id": rnd["decision_id"],
        "round_reused": True,
    }, gate)
    res["subscribed"] = _subscribed(ctx, [*res["spawned_cards"], *res.get("specialist_cards", [])])
    return {**res, **({"mechanical_verify_decision_id": original} if original else {})}


def _never_signal(pid: int, sig: int) -> None:
    """Superseding never terminates a worker (a held Card has none)."""


def _hold_one(conn: Any, hold: str, card_id: str, decision: Any) -> None:
    """Link ``card_id`` under ``hold``: Hermes refuses a Card a worker already claimed, in the same transaction that
    would claim it, and a held Card cannot be claimed (an unfinished parent)."""
    from hermes_cli import kanban_db

    try:
        kanban_db.link_tasks(conn, hold, card_id)
    except ValueError as exc:
        raise ValueError(refusal_reason(f"is already claimed or running and cannot be replaced safely ({exc})",
                                        decision)) from exc


def _release(conn: Any, workstream: str, hold: str) -> None:
    """Delete ``hold`` (Hermes then re-promotes every Card under it, unchanged)."""
    from hermes_cli import kanban_db

    cause: Optional[BaseException] = None
    try:
        released = kanban_db.delete_task(conn, hold)
    except (sqlite3.Error, OSError) as exc:
        released, cause = False, exc
    if not released:
        raise CardStateUnknown(f"the replaced round's Cards stay held under Card {hold} ({cause or 'not deleted'}): "
                               "no Card of it can start; archive or delete that Card to release them", workstream)


@contextmanager
def held(ctx: dict[str, Any], rounds: Sequence[Mapping[str, Any]]) -> Iterator[list[str]]:
    """Hold every Card of the replaced ``rounds`` under one new blocked Card before the replacing round is created,
    so no dispatcher claim can start one meanwhile. A Card claimed before its hold refuses the upgrade; that refusal,
    or any failure inside, deletes the hold and leaves the replaced rounds exactly as they were."""
    ids = [i for rnd in rounds for i in rnd["card_ids"]]
    with open_board(ctx["board"]) as conn:
        hold = create_workstream_task(
            conn, workstream=ctx["workstream"], title=f"[supersede] {ctx['pr_ref']}"[:120], created_by=PLUGIN_ID,
            initial_status="blocked", workspace_kind="scratch",
            body=HOLD_BODY.format(rounds=", ".join(str(r["decision_id"]) for r in rounds)))
        try:
            for card_id, rnd in ((i, r) for r in rounds for i in r["card_ids"]):
                _hold_one(conn, hold, card_id, rnd["decision_id"])
            ctx["round_guard"] = lambda txn: _still_held(txn, hold, ids, rounds[0]["decision_id"])
            yield [hold, *ids]
        except BaseException:
            _release(conn, ctx["workstream"], hold)
            raise
        finally:
            ctx.pop("round_guard", None)


def _still_held(conn: Any, hold: str, ids: Sequence[str], decision: Any) -> None:
    """Inside the replacing round's transaction: every replaced Card is still unstarted under ``hold``."""
    for card_id in ids:
        row = conn.execute("SELECT t.status, t.claim_lock, t.started_at, (SELECT COUNT(*) FROM task_links l WHERE "
                           "l.parent_id = ? AND l.child_id = t.id) AS held FROM tasks t WHERE t.id = ?",
                           (hold, card_id)).fetchone()
        if row is None or not row["held"] or card_state(dict(row)) != "queued":
            raise ValueError(refusal_reason("is already claimed or running and cannot be replaced safely", decision))


def retire(ctx: Mapping[str, Any], held_ids: Sequence[str], decision: Any) -> dict[str, Any]:
    """Archive every held Card (none can be claimed), then delete the hold. A failed write leaves the rest held:
    they never start, and the replacing round is the governing one."""
    from hermes_cli import kanban_db

    hold, ids = held_ids[0], held_ids[1:]
    retired: list[str] = []
    try:
        with open_board(ctx["board"]) as conn:
            for card_id in ids:
                kanban_db.add_comment(conn, card_id, PLUGIN_ID, SUPERSEDED_NOTE.format(decision=decision))
                if kanban_db.archive_task(conn, card_id, signal_fn=_never_signal):
                    retired.append(card_id)
            kanban_db.delete_task(conn, hold)
    except (sqlite3.Error, OSError, ValueError) as exc:
        return {"superseded_cards": retired, "supersede_incomplete": {
            "hold_card": hold, "held_cards": [i for i in ids if i not in retired], "error": type(exc).__name__}}
    return {"superseded_cards": retired}


def _round_evidence(ctx: Mapping[str, Any], mode: Any, supersedes: list[Any]) -> dict[str, Any]:
    """What the new ``spawn_verify`` row adds so later requests can match it: review base (always, even unknown),
    linked-document digest, zero hidden scenarios, the original mode and the rounds it supersedes."""
    out = {"contract_sha256": ctx.get("contract_sha256"), "zero_scope": True if ctx.get("zero_scope") else None,
           "verification_mode": mode, "supersedes": supersedes or None}
    return {"review_base": ctx.get("review_base"), **{k: v for k, v in out.items() if v}}


def admit_round(ctx: dict[str, Any], gate: dict[str, Any], panel: Optional[Mapping[str, Any]],
                receipt: Optional[Mapping[str, Any]], plan: Optional[Mapping[str, Any]], *,
                base: Mapping[str, Any], spawn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Under the board spawn lock, after every gate: replay the governing round (`admission`), refuse a conflicting
    one (``ValueError`` with its reason), or ``spawn`` the round, holding the queued rounds it supersedes (`held`)
    until it committed and then retiring them (`retire`)."""
    ctx["contract_sha256"] = contract_sha256(ctx)
    admit = admission(ctx, panel, receipt, plan)
    if admit["action"] == "refuse":
        raise ValueError(admit["reason"])
    if admit["action"] == "reuse":
        preflight_card_creation(ctx["workstream"], ctx["board"])  # a paused or closed Workstream replays nothing
        return reused_result(ctx, base, admit["round"], gate)
    ctx["round_evidence"] = _round_evidence(ctx, base.get("verification_mode"),
                                            [r["decision_id"] for r in admit["supersede"]])
    if not admit["supersede"]:
        return mv_spawned(spawn(), gate)
    with held(ctx, admit["supersede"]) as held_ids:
        res = spawn()
    return mv_spawned({**res, **retire(ctx, held_ids, ctx.get("spawn_decision"))}, gate)
