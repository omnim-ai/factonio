"""`/v2` workstream read model: `GET /v2/workstreams` summaries and `GET /v2/workstreams/{workstream}` unit detail.

Humble Object. The pure core (`project_workstream`, `summary_of`, `page_summaries` and their helpers) folds one
workstream's already-loaded live cards, `GET /cards` meta, governing trail rows, run timers and registry facts into
the detail payload; the list summary is a slice of that same detail, so list and detail agree by construction. Unit
states, holds, panels, countersigns, receipts and publish eligibility come from `metrics.workstream_summary` (never
re-decided here). `load_scope` is the thin shell: ONE read-only `kanban.db` connection and ONE `trail.db`
connection, each inside one read snapshot, serve the watermark, scope, versions, run timers, ``start_workstream``
titles and the batched `thread_cards` read of the workstreams whose version is not memoized yet.
"""

from __future__ import annotations

import base64
import copy
import binascii
import json
import os
import re
import sqlite3
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from types import MappingProxyType
from collections.abc import Mapping
from typing import Any, Hashable, NamedTuple, Optional, Sequence

from .. import metrics, summaries, trail
from ..config import config
from ..foundation.store_kanban import read_snapshot, resolve_kanban_db_path
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY
from ..metrics.card_scope import read_retry_records
from ..metrics.workstream_closure import done_in_force
from ..metrics.workstream_summary import (
    change_lifecycle,
    completion_durations,
    design_awaiting,
    settled_gate_snapshot,
    strip_tags,
    unit_gate_snapshot,
    unit_rounds,
    workstream_projection,
)
from ..metrics.workstream_summary.core import chrono_key, norm_phase
from ..metrics.workstream_summary.evidence import UNIT_EVIDENCE, attributable
from ..repos.forge import change_url, repo_forge_id
from ..verification.promise_wait import awaits_reply as awaits_reply
from ..trail import receipt_history_from_trail, rejection_dismissals
from ..trail.reserved_rows import round_links_on
from ..verification.retry_charges import NO_RECORDS
from . import actions as actions, ci_freshness, delivery, dependencies, framing, interventions, ledger, memo, owner_gate_reads, owner_gates, publish_bases, rejection_dismissal, retry_limit, sidebar, specialists, stack_parent, store, taxonomy
from . import specialist_reruns, unit_history
from .work_facts import last_activity, reviewed_digest, work_facts
from .intervention_reads import load_blocks
from .served import TITLE_MAX_CHARS, ServedLines, safe_lines, served_text
from .workstream_reads import RetryRepo, load_retry_inputs, load_runs as _runs, load_stop_events, start_whys as _start_whys
from .watermark import (
    STORE_UNAVAILABLE,
    StoreChangedError,
    StoreUnavailableError,
    Watermark,
    format_version,
    has_table,
    host_roots as host_roots,
    kanban_anchors,
    pin_kanban,
    pin_trail,
    status_shares_key,
    status_version,
    store_identities,
    trail_anchor,
    trail_anchors,
    watermark_on,
    workstream_maxima,
)
from .store_codec import Entry, Header
from .workstream_grains import (
    FLAGGED,
    GRAINS,
    VIEW,
    ReadSet,
    WorkstreamView,
    grain_versions as _grain_versions,
    persist,
    project_grained as _project_grained,
    restore,
    spec_inputs,
    stat_token as _stat_token,
)
from .unit_lines import STATUS_LINE_MAX as STATUS_LINE_MAX, status_line as status_line, unit_need
from .workstream_units import (
    Attempt,
    activity_rank,
    Card,
    NO_PUBLISH_BASES,
    Policy,
    PublishBases,
    UNIT_STAGES as UNIT_STAGES,
    WorkstreamFacts,
    card_attempts,
    current_iteration,
    change_view,
    checks_view,
    current_attempt as current_attempt,
    epoch_ms,
    featured_stage,
    gate_cells,
    gate_green as gate_green,
    lifecycle_unit,
    merge_gate_view,
    merge_state,
    mv_receipt,
    panel_view,
    publish_hold,
    round_verdicts as round_verdicts,
    round_clock,
    rounds_view,
    safe_card_id,
    served_panel_id as served_panel_id,
    settled_cards,
    stage_flow,
    stage_row,
    unit_activity,
    unit_word,
    vendor_of as vendor_of,
    with_stage_hints,
    workstream_title,
)
from .workstream_actions import (
    design_actions,
    land_block_reason as land_block_reason,
    max_rounds as max_rounds,
    publish_targets,
    retry_reason as retry_reason,
    retry_round as retry_round,
    retry_view,
    unit_actions,
    unit_policy,
    unit_round_facts,
)


# Legacy private names (tests).
_GRAINS = GRAINS
_stage = stage_row
_gate_cells = gate_cells

STATUSES: tuple[str, ...] = tuple(code for code, _ in taxonomy.WORKSTREAM_STATUSES)
STATUS_LABELS: dict[str, str] = dict(taxonomy.WORKSTREAM_STATUSES)
STATUS_TONES: dict[str, str] = {"needs_you": "warn", "attention": "bad", "in_progress": "info", "waiting": "muted",
                                "done": "ok"}
STAGE_STATES: tuple[str, ...] = ("pending", "running", "pass", "fail", "warn", "skipped", "needs_input")
SCOPES: tuple[str, ...] = ("global", "session")
LIST_PARAMS: tuple[str, ...] = ("scope", "session_id", "limit", "before", "status", "repo", "focus_session")
READ_ATTEMPTS = 3  # a store replaced (or, not WAL, changed) under the read is re-read, then fails closed (503)
_CURSOR_MAX_CHARS = 512
_DONE_STATES = frozenset({"done", "merged", "countersigned"})


# --- workstream status ----------------------------------------------------------------------------------------


def unit_timers(cards: Sequence[Card], attempts: Mapping[str, Attempt]) -> dict[str, Any]:
    """The unit's current-iteration clock, the `round_clock` of its newest round's `current_iteration`: integer
    ``active_seconds`` of the ended current attempts and every open one's start as ``live_anchors_ms`` (ascending;
    parallel lanes each count; ``anchor_epoch_ms`` the earliest, else ``None``), so live time = ``active_seconds +
    sum(now - a)``, exactly the sum of those cards' timers: earlier rounds, earlier attempts, checks run before a
    same-Card Build restart and queue gaps never count, and missing evidence serves ``active_seconds: None`` (no
    clock), never a zero. ``wall_seconds`` stays the unit's aggregate wall span over every round (``0`` before any
    completion)."""
    rounds = unit_rounds(sorted(cards, key=chrono_key))
    active, anchors = round_clock(current_iteration(rounds[-1], attempts) if rounds else (), attempts)
    wall, _ = completion_durations(cards, [])
    return {"active_seconds": active, "wall_seconds": wall or 0, "anchor_epoch_ms": anchors[0] if anchors else None,
            "live_anchors_ms": anchors}


def needs_you_counts(units: Sequence[Mapping[str, Any]], cards: Sequence[Card], trail_rows: Any, *,
                     closed: bool = False, snapshots: Any = None, gates: Optional[Mapping[str, Any]] = None
                     ) -> dict[str, int]:
    """Per inbox kind, this workstream's items that need the owner (all zero once it is ``closed``): replies to
    needs-input cards outside settled units (`settled_cards`), designs awaiting approval, units with an enabled Publish or Land, and settled
    failing rounds the owner can countersign now (an enabled ``countersign``: none while a Build retry runs or a lane
    is still open) of a Change ``snapshots`` confirm ``open`` (`change_lifecycle`); and of ``gates``
    (`owner_gates.project`) the plan and each merge-only question, once each whatever their choices (a promise approval
    shares its reply)."""
    if closed:
        return dict.fromkeys(NEEDS_YOU_KINDS, 0)
    settled = settled_cards(units, snapshots)
    enabled = [(u, a) for u in units for a in u["actions"] if a["enabled"]]
    return {
        "reply_blocked": sum(1 for c in cards if awaits_reply(c) and id(c) not in settled),
        "approve_design": sum(1 for c in cards if design_awaiting(c, cards, trail_rows)),
        "publish_change": sum(1 for _, a in enabled if a["kind"] == "publish_change"),
        "land_change": sum(1 for _, a in enabled if a["kind"] == "land_change"),
        "review_rejection": sum(1 for u, a in enabled if a["kind"] == "countersign"
                                and change_lifecycle(u, snapshots) == "open"),
        "specialist_rejection": sum(1 for u in units for a in (u.get("specialist_review") or {}).get("actions", ())
                                    if a["enabled"] and a["kind"] == "countersign_specialists"
                                    and change_lifecycle(u, snapshots) == "open"),
        "retry_limit_decision": sum(1 for u in units if any(a["enabled"] for a in u["actions"]
                                                            if a["kind"] == "record_retry_decision")),
        "plan_decision": int(bool(gates and gates["plan"])),
        "merge_only_limit": len(gates["limits"]) if gates else 0,
    }


LIVE_CARD_STATUSES = frozenset({"running", "ready", "todo", "blocked", "triage"})


def is_active(cards: Sequence[Card], closed: bool) -> bool:
    """A workstream is ``active`` while it is not closed and has at least one live card (`LIVE_CARD_STATUSES`)."""
    return not closed and any(c.get("status") in LIVE_CARD_STATUSES for c in cards)


NEEDS_YOU_KINDS: tuple[str, ...] = ("reply_blocked", "approve_design", "publish_change", "land_change",
                                    "review_rejection", "specialist_rejection", "retry_limit_decision", "plan_decision",
                                    "merge_only_limit")  # live human gates only; an audit finding is never one


def workstream_status(summary: Mapping[str, Any], units: Sequence[Mapping[str, Any]], needs: Mapping[str, int]) -> str:
    """5-state status: ``done`` whenever the one closure rule (`metrics.workstream_closure.workstream_closure`) holds,
    so a standing Done outranks historical rejections (a new or live card reopens it); otherwise, highest first,
    ``needs_you`` (a live human gate of `needs_you_counts`: reply, design awaiting, publish, land-ready or an enabled
    countersign of an open Change) > ``attention`` (unresolved reject / block / inconclusive or a held unit) >
    ``in_progress`` (a running card or live check) > ``waiting`` (between units, CI wait, queued, defined-only)."""
    if summary["closed"]:
        return "done"
    if any(needs.get(k) for k in NEEDS_YOU_KINDS):
        return "needs_you"
    if summary["state"] == "attention":
        return "attention"
    if summary["running_count"] or summary["has_live_checks"] or any(u["state"] == "running" for u in units):
        return "in_progress"
    return "waiting"


# Served ``status_reason`` of a ``waiting`` workstream, keyed by the closure's ``waiting_reason``.
STATUS_REASONS: dict[str, str] = {"between_units": "Between units", delivery.AWAITS_RELEASE: "Waiting for the combined release"}


def status_reason(status: str, summary: Mapping[str, Any]) -> Optional[str]:
    """The one-line reason a ``waiting`` workstream waits, else ``None``."""
    return STATUS_REASONS.get(str(summary.get("waiting_reason"))) if status == "waiting" else None


def _arena_view(arena: Mapping[str, Any], roots: Sequence[str] = ()) -> Optional[dict[str, Any]]:
    aid = safe_card_id(arena.get("arena_id"))
    if aid is None:
        return None
    candidates = arena.get("candidates")
    return {"arena_id": aid, "title": served_text(arena.get("title"), roots=roots),
            "status": served_text(arena.get("status"), 40, roots) or "unknown",
            "target": served_text(arena.get("target"), 40, roots) or "define",
            "created_ms": epoch_ms(arena.get("created_at")), "candidate_count": len(candidates)
            if isinstance(candidates, list) else 0}


def with_attention(detail: Mapping[str, Any], unit_items: Mapping[str, Mapping[str, Any]],
                   framing_items: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """``detail`` with each unit's ``need``, `unit_activity` and `status_line` decided by its first inbox item in
    ``unit_items`` (key -> item, needs-you first: the caller's `inbox.workstream_refs`), else its own, units stably
    sorted by `activity_rank`; each ``framing_steps`` entry links its first needs-you ``framing_items`` item."""
    units = [u if (item := unit_items.get(u["key"])) is None else
             {**u, "need": unit_need(item), "status_line": status_line(u, item)} for u in detail["units"]]
    ranked = sorted(({**u, "activity": unit_activity(u)} for u in units), key=activity_rank)
    return {**detail, **dependencies.in_served_order(detail, ranked),
            "framing_steps": framing.with_needs(detail["framing_steps"], detail["framing_cards"], framing_items)}


def _merge_gate(unit: Mapping[str, Any], gate: Optional[Mapping[str, Any]], facts: WorkstreamFacts
                ) -> Optional[dict[str, Any]]:
    """The served `merge_gate_view` plus ``ready_to_land``: ``True`` for a merged Unit, else exactly the land
    precondition (`land_block_reason` under policy ``ask``, so readiness never depends on who lands it) and, for a combined
    release, all that holds its landing (`delivery.resolve`)."""
    view = merge_gate_view(unit, settled_gate_snapshot(unit, facts.meta.get("change_gates")) if unit["merged"] else gate,
                           unit_policy(unit, facts)[1])
    if view is None:
        return None
    held = unit.get("land_held") or land_block_reason(unit, gate, "ask") is not None
    return {**view, "ready_to_land": bool(unit["merged"]) or not held}


def _unit_detail(unit: Mapping[str, Any], facts: WorkstreamFacts, panels: Any,
                 rounds: Optional[Sequence[Sequence[Card]]], history: unit_history.UnitHistory,
                 retry: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """The served detail of one Unit row whose ``merged`` is already its `lifecycle_unit` resolution."""
    if (change := change_view(unit, facts)) is None and unit["merged"]:
        unit = {**unit, "merged": False}  # no servable Change to rest it on: never claim merged (fail closed)
    change, gate = delivery.served_change(change, unit), unit.get("fork_gate") or unit_gate_snapshot(unit, facts.meta.get("change_gates"))
    rounds = unit_rounds(unit["cards"]) if rounds is None else rounds
    flow, roots = stage_flow(unit, gate, facts.attempts, rounds), facts.host_roots
    key = served_text(unit["key"], roots=roots)
    merge_gate = _merge_gate(unit, gate, facts)
    gate_state = merge_state(unit, gate, flow[2]["status"], bool(merge_gate and merge_gate["ready_to_land"]),
                             change is not None)
    badge, tone = unit.get("word") or publish_hold(unit, facts) or unit_word(unit["badge"], unit["tone"], gate_state, (change or {}).get("state"))
    detail = {
        "key": key or "unit", "title": served_text(unit["title"], TITLE_MAX_CHARS, roots) or key or "Unit",
        "state": unit["state"], "spine": [s["status"] for s in flow], "badge": badge, "tone": tone,
        "change": change, "featured_stage": featured_stage(flow), "merge_state": gate_state,
        "fast_path": mv_receipt(unit).get("blackbox_mode") == BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY,
        "retry": retry_view(unit["cards"], facts.meta.get("max_retries"), rounds),
        "stage_flow": flow, "checks": checks_view(unit, gate, roots), "merge_gate": merge_gate,
        "rounds": [{**r, "mechanical": mech, "cards": [{**c, **extra} for c, extra in zip(r["cards"], row, strict=True)]}
                   for r, row, mech in zip(rounds_view(unit["cards"], facts.attempts, roots, rounds), history.cards,
                                           history.mechanical, strict=True)], "panel": panel_view(unit, panels, roots),
        "countersign": {"id": safe_card_id(unit["countersign_id"]) or "unknown", "panel_id": unit["covered_panel_id"]}
        if unit["countersigned"] else None,
        "actions": unit["actions"], **unit_timers(unit["cards"], facts.attempts), "need": None,
        "specialist_review": unit["specialist_review"], "retry_summary": history.retry_summary,
    }
    detail = retry_limit.apply(with_stage_hints(detail, unit), retry, facts.attempts, facts.cards)
    return {**detail, "activity": unit_activity(detail), "status_line": delivery.status_line(unit, facts) or status_line(detail)}


def block_message(card: Card, blocks: Mapping[str, Any], roots: Sequence[str] = ()) -> Optional[ServedLines]:
    """The whole worker message of a card's current block: its latest `blocked` event reason (what `kanban block
    --reason` records; ``blocks``: `intervention_reads.load_blocks`), else the card's own reason field; served by
    the detail's line policy (`interventions.message_lines`), so list and detail withhold the same lines."""
    raw = (blocks.get(str(card.get("id"))) or {}).get("reason")
    raw = raw if isinstance(raw, str) and raw.strip() else card.get("block_reason")
    return interventions.message_lines(raw, roots)


def reply_fact(card: Card, blocks: Mapping[str, Any], roots: Sequence[str], unit_key: Optional[str] = None
               ) -> dict[str, Any]:
    """One ``reply`` fact: `card_fact`, the served block ``reason`` (one clipped line of the message lines no policy
    withheld), the whole served ``message`` (withheld lines as placeholders), the card ``status`` and its current
    ``block`` facts (`interventions.reply_brief` reads them)."""
    served = block_message(card, blocks, roots)
    message = served.text if served is not None else None
    reason = served_text(safe_lines(served), roots=roots) if served is not None else None
    return {**card_fact(card, roots, unit_key), "reason": reason, "message": message, "phase": norm_phase(card),
            "status": card.get("status"), "block": blocks.get(str(card.get("id")))}


def attention_facts(facts: WorkstreamFacts, unit_rows: Sequence[Mapping[str, Any]], trail_rows: Any
                    ) -> dict[str, list[dict[str, Any]]]:
    """What the inbox reads beyond the detail, oldest first: the needs-input cards outside settled units (``reply``,
    with their `block_reason`), the designs awaiting the owner (``designs``) and the open audit rows (``audit``,
    served as ``audit_count``, never needs-you); plus the Merge Gate refresh targets ``POST /v2/refresh`` kicks
    (``gate_targets``)."""
    roots = facts.host_roots
    settled = settled_cards(unit_rows, facts.meta.get("change_gates"))
    owner = {id(c): u["key"] for u in unit_rows for c in u["cards"]}

    def view(card: Card) -> dict[str, Any]:
        return card_fact(card, roots, _unit_key(owner.get(id(card)), roots))

    ordered = sorted(facts.cards, key=chrono_key)
    return {"reply": [reply_fact(c, facts.block_reasons, roots, _unit_key(owner.get(id(c)), roots))
                      for c in ordered if awaits_reply(c) and id(c) not in settled],
            "designs": [view(c) for c in ordered if design_awaiting(c, facts.cards, trail_rows)],
            "audit": [dict(row) for row in facts.audit], "gate_targets": [dict(t) for t in facts.gate_targets]}


def card_fact(card: Card, roots: Sequence[str], unit_key: Optional[str] = None) -> dict[str, Any]:
    """``{card_id, created_ms, title, unit_key}`` of one attention card, served text scrubbed."""
    return {"card_id": safe_card_id(card.get("id")), "created_ms": epoch_ms(card.get("created_at")),
            "title": served_text(strip_tags(card.get("title")), TITLE_MAX_CHARS, roots), "unit_key": unit_key}


def loose_replies(cards: Sequence[Card], blocks: Mapping[str, Any], roots: Sequence[str] = ()
                  ) -> list[dict[str, Any]]:
    """The ``reply`` facts (`attention_facts` shape, ``unit_key`` ``None``) of workstream-less cards, oldest first."""
    return [reply_fact(c, blocks, roots) for c in sorted(cards, key=chrono_key) if awaits_reply(c)]


def _unit_key(key: Any, roots: Sequence[str]) -> Optional[str]:
    """A unit key exactly as `_unit_detail` serves it (``None`` for a card outside every unit)."""
    return None if key is None else served_text(key, roots=roots) or "unit"


def project_workstream(facts: WorkstreamFacts) -> dict[str, Any]:
    """The full `GET /v2/workstreams/{workstream}` payload of one workstream (pure)."""
    return project_view(facts)[0]


def project_view(facts: WorkstreamFacts) -> WorkstreamView:
    """``(detail, attention facts)`` of one workstream from one `workstream_projection` (pure)."""
    rows = facts.meta.get("governing_trail")
    # Each Unit's rounds and their attributed receipts decide its status, actions and detail (`build_unit`).
    project = partial(workstream_projection, facts.workstream, meta={**facts.meta, UNIT_EVIDENCE: facts.evidence}, trail_rows=rows,
                      arenas=facts.arenas)
    summary, units, panels = project(facts.cards)
    past = {id(c) for u in units if (facts.delivery or delivery.DIRECT).was_combined(u) for c in u["cards"]}
    if past:  # rounds of an earlier integration branch: neither a Unit nor the release now, and they hold nothing
        units = [u for u in units if not any(id(c) in past for c in u["cards"])]
        summary = {**summary, "state": project([c for c in facts.cards if id(c) not in past])[0]["state"]}
    rounds, retired = unit_round_facts(units, facts)  # one retirement decision: both countersigns, counts, items
    views = retry_limit.unit_views(facts.retry, facts.workstream, facts.cards, facts.attempts, facts.host_roots)
    spent = specialist_reruns.budget(facts, views)
    reviewed = delivery.resolve([{**u, "specialist_review": specialists.unit_review(u, facts, retired, spent)} for u in units],  # holds land
                                facts, panels)
    retry = [retry_limit.view_of(views, u["cards"], lifecycle_unit(u, facts)["merged"] or change_lifecycle(
        u, facts.meta.get("change_gates")) == "closed") for u in reviewed]
    unit_rows = [{**u, "merged_prs": summary["merged_prs"], "actions": [*unit_actions(
        u, unit_gate_snapshot(u, facts.meta.get("change_gates")), facts, panels, r, retired), *(v["actions"] if v else ())]}
        for u, r, v in zip(reviewed, rounds, retry, strict=True)]
    closed = summary["closed"] is True
    unit_rows, rejections = rejection_dismissal.resolve(unit_rows, facts, rounds, closed)  # after every retirement
    attention = attention_facts(facts, unit_rows, rows)
    gates, unit_of = _gates(facts, unit_rows, attention["reply"], closed)
    unit_rows = [{**u, "actions": [*u["actions"], *owner_gates.actions_of(gates, unit_of, _unit_key(u["key"], facts.host_roots))]}
                 for u in unit_rows]
    needs = needs_you_counts(unit_rows, facts.cards, rows, closed=closed, snapshots=facts.meta.get("change_gates"), gates=gates)
    status = workstream_status(summary, unit_rows, needs)
    planned = summary.get("planned_units")
    amends = retry_limit.amendment_ids(facts.retry)  # a stamped Define amendment is its Unit's, not a framing step
    framing_raw = [c for c in _framing_raw(facts, unit_rows) if str(c.get("id")) not in amends]
    detail_arenas = [a for a in (_arena_view(x, facts.host_roots) for x in facts.arenas) if a is not None]
    countersigns = unit_history.index_countersigns(rows)
    served = [lifecycle_unit(u, facts) for u in unit_rows]
    histories = [unit_history.unit_history(u, facts, panels, countersigns=countersigns) for u in served]
    latest_ms, undated_ms = last_activity(facts, summary["latest_activity_at"])
    details = sidebar.with_sidebar([sidebar.UnitInput(u, _unit_detail(u, facts, panels, r, h, v), h)
                                    for u, r, h, v in zip(served, rounds, histories, retry, strict=True)],
                                   facts, max_rounds(facts.meta.get("max_retries")), panels, countersigns, retired.units, retired.builds, views)
    own = [i for i, u in enumerate(unit_rows) if not u.get("release")]  # the combined release is no Unit
    released = [i for i, u in enumerate(unit_rows) if u.get("release")]
    own_rows, own_cards, own_rounds = [unit_rows[i] for i in own], [unit_rows[i]["cards"] for i in own], [rounds[i] for i in own]
    detail = dependencies.attach({
        "workstream": facts.workstream,
        "title": workstream_title(facts.workstream, facts.meta.get("display_name"), facts.start_why, facts.cards,
                                  facts.host_roots),
        "repo": served_text(summary["repo"], roots=facts.host_roots),
        "mode": served_text(summary["mode"], 40, facts.host_roots), "status": status,
        "status_label": STATUS_LABELS[status], "status_reason": status_reason(status, summary),
        "tone": STATUS_TONES[status],
        "units": [details[i] for i in own], **delivery.served_fields(facts),
        "release": delivery.release_view([served[i] for i in released], [details[i] for i in released], facts),
        "planned_units": planned if type(planned) is int and planned >= 0 else None,
        "done_units": sum(1 for u in own_rows if u["is_complete"] or u["merged"] or u["state"] in _DONE_STATES),
        "running_count": int(summary["running_count"]), "needs_you_count": sum(needs.values()),
        "active": is_active(facts.cards, closed),
        "audit_count": len(facts.audit),
        "latest_activity_ms": latest_ms, "created_ms": epoch_ms(summary["created_at"]),
        "version": facts.version, "paused": None, "pause": None,  # served per request (`workstream_pause.with_pause`)
        "arenas": detail_arenas,
        "actions": [*design_actions(facts, rows), *(a for i in released for a in unit_rows[i]["offers"]), *owner_gates.actions_of(gates, unit_of, None)], "human_decision_count": facts.human_decisions,
        **framing.served(summary["framing"], framing_raw, detail_arenas, facts, bool(units)),
    }, facts.spec_text, own_cards, own_rounds)
    items = {_unit_key(u["key"], facts.host_roots): v["item"] for u, v in zip(unit_rows, retry, strict=True)
             if v is not None and v["item"] is not None}
    reasons = {_unit_key(u["key"], facts.host_roots): v["blocked_reason"] for u, v in zip(unit_rows, retry, strict=True) if v is not None}
    return detail, {**attention, "gates": gates, "closed": closed, "publish_targets": delivery.base_targets(reviewed, facts) if facts.delivery and facts.delivery.bound else publish_targets(reviewed, facts, panels), "retry": items, "retry_reasons": reasons, "rejections": {
        _unit_key(k, facts.host_roots): v for k, v in rejections.items()}, "ci_freshness": ci_freshness.index(own_rows, facts),
                    "stack_waits": dependencies.stack_waits(detail, own_cards, own_rounds, facts.stacks),
                    "work": {"undated_ms": undated_ms, "name_readable": facts.name_readable, "done_id": facts.done_id, "reviewed": reviewed_digest(facts, unit_rows, closed), **work_facts(own_rows, facts.cards, facts.meta.get("change_gates"), summary["has_live_checks"],
                                       detail["dependency_plan"], detail["planned_units"], facts.spec_text, facts.spec_readable,
                                       delivery.is_settled(facts, detail["release"]))}}


def _gates(facts: WorkstreamFacts, unit_rows: Sequence[Mapping[str, Any]], replies: Sequence[Mapping[str, Any]],
           closed: bool) -> tuple[dict[str, Any], dict[str, Optional[str]]]:
    """The workstream's `owner_gates.project` (nothing once ``closed``) and each Unit Card's served Unit key."""
    snapshots = facts.meta.get("change_gates")
    unit_of = {str(c.get("id")): _unit_key(u["key"], facts.host_roots) for u in unit_rows for c in u["cards"]}
    settled = {str(c.get("id")) for u in unit_rows if change_lifecycle(u, snapshots) in ("merged", "closed")
               for c in u["cards"]}
    return owner_gates.project(None if closed else facts.gates, unit_of,
                               {str(r["card_id"]) for r in replies}, settled,
                               {str(c.get("id")): epoch_ms(c.get("created_at")) for c in facts.cards}, facts.host_roots), unit_of


def unit_card_ids(detail: Mapping[str, Any], unit_key: str) -> frozenset[str]:
    """The card ids of the served unit ``unit_key`` of one `project_workstream` payload (every round's cards), else
    empty."""
    return frozenset(c["id"] for u in detail["units"] if u["key"] == unit_key for r in u["rounds"] for c in r["cards"]
                     if safe_card_id(c["id"]))


def _framing_raw(facts: WorkstreamFacts, unit_rows: Sequence[Mapping[str, Any]]) -> list[Card]:
    """Every Define / Design card outside every unit, oldest first."""
    owned = {id(c) for u in unit_rows for c in u["cards"]}
    return [c for c in sorted(facts.cards, key=chrono_key) if norm_phase(c) in ("define", "design") and id(c) not in owned]


SUMMARY_KEYS: tuple[str, ...] = (
    "workstream", "title", "repo", "mode", "status", "status_label", "status_reason", "tone", "framing", "planned_units", "done_units",
    "running_count", "needs_you_count", "active", "audit_count", "latest_activity_ms", "created_ms", "version",
    "human_decision_count", "framing_steps", "paused", "dependency_plan", *delivery.FIELDS,
)


UNIT_SUMMARY_KEYS: tuple[str, ...] = ("key", "title", "state", "spine", "badge", "tone", "change", "featured_stage",
                                      "merge_state", "activity", "status_line", "active_seconds", "live_anchors_ms",
                                      "need", "retry_summary", "queue_reason", "stage_hints", "sidebar")


def summary_of(detail: Mapping[str, Any], needs: Sequence[Mapping[str, Any]],
               framing_need: Optional[Mapping[str, Any]] = None, in_session: Optional[bool] = None) -> dict[str, Any]:
    """The list summary: the detail's summary fields with units cut to `UNIT_SUMMARY_KEYS`, plus ``needs`` (the
    first needs-you inbox items) and ``framing_need`` (the first needs-you item outside every unit), both from
    `inbox.workstream_refs`, which the caller builds: this module never imports `inbox`; `framing.active` and the
    caller's ``in_session`` (``None`` without a focused session)."""
    return {**{k: detail[k] for k in SUMMARY_KEYS}, "needs": [dict(n) for n in needs],
            "framing_need": dict(framing_need) if framing_need is not None else None,
            "framing_active": framing.active(detail["framing_cards"]), "in_session": in_session, "finished": detail.get("finished"),
            "units": [{**{k: u[k] for k in UNIT_SUMMARY_KEYS}, "retry_limit": retry_limit.summary(u.get("retry_limit"))}
                      for u in detail["units"]]}


# --- list query & keyset paging (pure) ------------------------------------------------------------------------


@dataclass(frozen=True)
class ListQuery:
    scope: str = "global"
    session_id: Optional[str] = None
    limit: int = taxonomy.LIST_LIMIT_DEFAULT
    before: Optional[tuple[int, str]] = None
    status: Optional[str] = None
    repo: Optional[str] = None  # registered repository full name (``owner/name``), lowercase
    focus_session: Optional[str] = None  # chat session whose workstreams are marked ``in_session`` (global only)


def _clean_param(value: str, name: str) -> str:
    if not value.strip() or len(value) > 200 or any(ord(ch) < 32 or ord(ch) == 0x7F for ch in value):
        raise ValueError(f"{name} must be a non-blank string of at most 200 characters without control characters.")
    return value


def encode_page_cursor(created_ms: Optional[int], workstream: str) -> str:
    raw = json.dumps({"c": created_ms or 0, "v": 1, "w": workstream}, sort_keys=True, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def decode_page_cursor(text: str) -> tuple[int, str]:
    """Strict inverse of `encode_page_cursor`: ``(created_ms, workstream)``; anything else raises ``ValueError``."""
    if not 0 < len(text) <= _CURSOR_MAX_CHARS or not re.fullmatch(r"[A-Za-z0-9_-]+", text):
        raise ValueError("before must be a cursor returned by GET /v2/workstreams.")
    try:
        body = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise ValueError("before must be a cursor returned by GET /v2/workstreams.") from None
    if not isinstance(body, dict) or sorted(body) != ["c", "v", "w"] or body["v"] != 1 or type(body["c"]) is not int \
            or body["c"] < 0 or not isinstance(body["w"], str) or encode_page_cursor(body["c"], body["w"]) != text:
        raise ValueError("before must be a cursor returned by GET /v2/workstreams.")
    return body["c"], validate_workstream_slug(body["w"], "before")


def parse_scope(params: Mapping[str, str]) -> tuple[str, Optional[str]]:
    """``(scope, session_id)``: ``scope`` defaults to ``global``; ``session`` requires a non-blank ``session_id``, which
    ``global`` never takes (``ValueError`` names the bad parameter)."""
    scope = params.get("scope", "global")
    if scope not in SCOPES:
        raise ValueError("scope must be global or session.")
    session = _clean_param(params["session_id"], "session_id") if "session_id" in params else None
    if (scope == "session") != (session is not None):
        raise ValueError("session_id is required with scope=session and not allowed with scope=global.")
    return scope, session


def parse_focus(params: Mapping[str, str], scope: str) -> Optional[str]:
    """The optional ``focus_session``: a non-blank chat session id, allowed only with ``scope=global``."""
    if "focus_session" not in params:
        return None
    if scope != "global":
        raise ValueError("focus_session is allowed only with scope=global.")
    return _clean_param(params["focus_session"], "focus_session")


def parse_list_query(params: Mapping[str, str], registry: Mapping[str, Any]) -> ListQuery:
    """`GET /v2/workstreams` query (already restricted to `LIST_PARAMS`); ``ValueError`` names the bad parameter."""
    scope, session = parse_scope(params)
    limit, status = taxonomy.parse_list_filters(params)
    return ListQuery(scope, session, limit, decode_page_cursor(params["before"]) if "before" in params else None,
                     status, registered_full_name(params["repo"], registry) if "repo" in params else None,
                     parse_focus(params, scope))


def registered_full_name(slug: str, registry: Mapping[str, Any]) -> str:
    """The lowercase ``owner/name`` of a registered Repository ``slug``, else ``ValueError``."""
    entry = registry.get(slug)
    full = entry.get("repo") if isinstance(entry, Mapping) else None
    if not isinstance(full, str) or not full.strip():
        raise ValueError("repo must be a registered repository slug.")
    return full.strip().lower()


def _order_key(summary: Mapping[str, Any]) -> tuple[int, str]:
    return -(summary["created_ms"] or 0), str(summary["workstream"])


def page_summaries(summaries_: Sequence[Mapping[str, Any]], query: ListQuery) -> dict[str, Any]:
    """Newest first by creation time (slug ASC on ties) keyset page after ``query.before``; ``total_count`` and the
    per 5-state status ``counts`` both cover the fully filtered (scope, repo and status) set, so they always agree."""
    matched = sorted((s for s in summaries_ if (query.repo is None or str(s["repo"] or "").lower() == query.repo)
                      and (query.status is None or s["status"] == query.status)), key=_order_key)
    counts = {status: sum(1 for s in matched if s["status"] == status) for status in STATUSES}
    after = [s for s in matched if query.before is None or _order_key(s) > (-query.before[0], query.before[1])]
    page = after[:query.limit]
    more = len(after) > len(page)
    cursor = encode_page_cursor(page[-1]["created_ms"], page[-1]["workstream"]) if more else None
    return {"scope": query.scope, "workstreams": list(page), "next_cursor": cursor, "has_more": more,
            "total_count": len(matched), "counts": counts}


# --- thin `mode=ro` shell -------------------------------------------------------------------------------------


def _slugs(names: Sequence[str]) -> list[str]:
    out = []
    for name in names:
        try:
            out.append(validate_workstream_slug(name))
        except ValueError:
            continue
    return out


def _registry_entry(registry: Mapping[str, Any], repo: Any) -> Optional[tuple[str, Mapping[str, Any]]]:
    want = repo.strip().lower() if isinstance(repo, str) else ""
    for slug, entry in registry.items():
        if want and isinstance(entry, Mapping) and str(entry.get("repo") or "").strip().lower() == want:
            return str(slug), entry
    return None


def _changes(cards: Sequence[Card], registry: Mapping[str, Any]) -> dict[tuple[str, int], dict[str, Any]]:
    out: dict[tuple[str, int], dict[str, Any]] = {}
    for card in cards:
        pr = card.get("pr")
        if not isinstance(pr, Mapping) or not isinstance(pr.get("repo"), str) or type(pr.get("number")) is not int:
            continue
        key = (pr["repo"].lower(), pr["number"])
        if key in out:  # the value depends only on the key: `_registry_entry` matches case-insensitively
            continue
        hit = _registry_entry(registry, pr["repo"])
        entry = dict(hit[1], slug=hit[0]) if hit else None
        try:
            forge: Optional[str] = repo_forge_id(entry)
        except ValueError:
            forge = None
        url = change_url(entry, pr["number"]) if entry else None
        out[key] = {"forge": forge, "url": url}
    return out


def _policy(registry: Mapping[str, Any], repo: Any, cache: Optional[dict[str, Policy]] = None) -> Policy:
    """``(effective merge_policy, merge_method or None when invalid, registered slug)`` of one repository; with a
    ``cache`` (one per `_project_batch`) each normalized repository reads `config.yaml` once."""
    want = repo.strip().lower() if isinstance(repo, str) else ""
    if cache is not None and want in cache:
        return cache[want]
    hit = _registry_entry(registry, repo)
    entry = dict(hit[1], slug=hit[0]) if hit else None
    try:
        method: Optional[str] = config.resolve_merge_method(repo=entry) if entry else config.resolve_merge_method()
    except ValueError:
        method = None
    out = config.resolve_merge_policy(repo=entry), method, hit[0] if hit else None
    if cache is not None:
        cache[want] = out
    return out


def _card_repos(cards: Sequence[Card]) -> set[str]:
    """Every repository a card's ``pr`` / ``local_target`` / ``repo_stamp`` names (`unit_policy`, `retirements`)."""
    out = set()
    for card in cards:
        for target in (card.get("pr"), card.get("local_target"), {"repo": card.get("repo_stamp")}):
            repo = target.get("repo") if isinstance(target, Mapping) else None
            if isinstance(repo, str) and repo.strip():
                out.add(repo.strip())
    return out


def _facts(ws: str, result: Mapping[str, Any], registry: Mapping[str, Any], whys: Mapping[str, str],
           runs: Mapping[str, list[dict[str, Any]]], version: str, roots: tuple[str, ...],
           reasons: Mapping[str, Any], audit: Sequence[Mapping[str, Any]], human: Optional[int],
           policies: Optional[dict[str, Policy]] = None, mine: Optional[Sequence[Card]] = None,
           receipts: Sequence[Mapping[str, Any]] = (), seq: Optional[Mapping[str, int]] = None,
           retry: Optional[retry_limit.RetryInputs] = None, builds: Sequence[Card] = ()) -> Optional[WorkstreamFacts]:
    """One workstream's `WorkstreamFacts`: cards carry their board order (``seq``: same-second ties); ``builds``."""
    seq = seq or {}
    cards = [{**c, "seq": seq[str(c.get("id"))]} if str(c.get("id")) in seq else c
             for c in (result.get("cards") if mine is None else mine) or ()
             if isinstance(c, dict) and c.get("workstream") == ws]
    if not cards:
        return None
    meta = (result.get("workstreams") or {}).get(ws) or {}
    policy, method, slug = _policy(registry, meta.get("repo"), policies)
    own = {str(c.get("id")): runs[str(c.get("id"))] for c in cards if str(c.get("id")) in runs}
    attempts = card_attempts(cards, {k: [(r["started_at"], r["ended_at"]) for r in v] for k, v in own.items()})
    arenas = [a for a in result.get("arenas") or () if isinstance(a, Mapping) and a.get("workstream") == ws]
    repo_policies = {repo.lower(): _policy(registry, repo, policies) for repo in _card_repos([*cards, *builds])}
    return WorkstreamFacts(ws, cards, meta, arenas, whys.get(ws), attempts, policy, method, slug,
                           _changes(cards, registry), version,
                           repo_policies, roots, reasons, audit,
                           metrics.open_gate_targets(meta, metrics.change_gate_targets(cards, registry)),
                           human, runs=own, receipts=receipts, retry=retry, builds=builds,
                           retry_repos={} if retry is None else {
                               s: _repo_limit(registry, s) for _, _, s in repo_policies.values() if s is not None})


def _project_batch(names: list[str], registry: Mapping[str, Any], versions: Mapping[str, str],
                   roots: tuple[str, ...], kconn: sqlite3.Connection, tconn: Optional[sqlite3.Connection],
                   live: Mapping[str, list[dict[str, Any]]], audits: Mapping[str, Sequence[Mapping[str, Any]]],
                   index: specialists.RosterIndex, reads: Optional[dict[str, ReadSet]] = None,
                   shares: Optional[dict[str, metrics.StatusShare]] = None, specs: Optional[Mapping[str, Any]] = None,
                   reviewed: Optional[dict[str, specialists.Reviewed]] = None,
                   published: PublishBases = NO_PUBLISH_BASES,
                   questions: Optional[owner_gate_reads.Questions] = None) -> dict[str, WorkstreamView]:
    """Project ``names`` over the request's open stores (each already inside its read snapshot), its one live
    Mechanical Verification progress read ``live`` and its open audit rows ``audits``; ``reads`` receives each
    name's gate targets and `summaries.db` keys (`ReadSet`), ``shares`` each name's `GET /status` share
    (`metrics.thread_cards` ``status_shares``), ``specs`` its `spec_inputs`, ``reviewed`` what each name's
    `specialists.with_reviews` decided over ``index`` (`specialists.rosters`); ``published``: the read's remote bases; ``questions``: its open
    merge-only questions."""
    gates: dict[str, list[dict[str, Any]]] = {}
    keys, unread, snapshots = dict[str, Any](), set[str](), dict[str, dict[str, Any]]()  # snapshots: archival-inclusive closure ``cards``
    result = metrics.thread_cards(resolve_kanban_db_path(), workstreams=names, conn=kconn, trail_conn=tconn, live_checks=live,
                                  gate_targets=gates, summary_keys=keys, summary_unread=unread, status_shares=shares, closure_inputs=snapshots)
    whys, (runs, seq) = _start_whys(tconn, names), _runs(kconn, names)
    cards = [c for c in result.get("cards") or () if isinstance(c, dict)]
    stops = load_stop_events(kconn, cards)
    cards = [unit_history.without_answered_block(c, stops.get(str(c.get("id")), ())) for c in cards]
    by_ws: dict[Any, list[dict[str, Any]]] = {}
    for card in cards:
        by_ws.setdefault(card.get("workstream"), []).append(card)
    receipts = receipt_history_from_trail(names, conn=tconn, keep=attributable(by_ws, runs))  # never others
    reasons, policies = load_blocks(kconn, tconn, cards, registry), dict[str, Policy]()
    humans, remotes, dismissals = ledger.human_counts_on(tconn, names), stack_parent.registered(registry), rejection_dismissals.rows_on(tconn, names)
    delivered = delivery.load(tconn, names, registry, published)
    metas = {ws: delivery.open_meta((result.get("workstreams") or {}).get(ws) or {}, delivered[ws]) for ws in names}
    result = {**result, "workstreams": metas}
    retry = load_retry_inputs(kconn, tconn, names, {ws: _retry_repo(registry, metas[ws], policies) for ws in names}, reviewed=[
        ws for ws in names if specialists.may_apply(registry, index, (*_card_repos(by_ws.get(ws, [])), metas[ws].get("repo")))])
    gated = owner_gate_reads.load_gates(kconn, tconn, names, registry, cards, reasons, questions or {})
    links = round_links_on(tconn, names)
    batch, records = dict[str, WorkstreamFacts](), read_retry_records(conn=tconn) if tconn is not None else NO_RECORDS
    for ws in names:
        mine = by_ws.get(ws, [])
        if reads is not None:
            reads[ws] = ((*gates.get(ws, ()), *delivered[ws].read_targets), metrics.summary_read_set(mine, ws, keys.get(ws)))
        facts = _facts(ws, result, registry, whys, runs, versions[ws], roots, reasons, audits.get(ws, ()),
                       None if humans is None else humans[ws], policies, mine, [*receipts.get(ws, ()), *live.get(ws, ())],
                       seq, retry.get(ws), metrics.build_stamps(snapshots.get(ws, {}).get("cards") or (), seq))
        if facts is not None:
            batch[ws] = replace(facts, delivery=delivered[ws], gate_targets=[*facts.gate_targets, *delivered[ws].gate_targets], gates=gated.get(ws), spec_text=(spec := (specs or {}).get(ws, (None, "absent")))[0], spec_readable=spec[0] is not None or spec[1] == "absent", name_readable="workstream_name" not in unread, done_id=done_in_force(snapshots.get(ws, {})), stop_events=stops, publish_bases=published, retries=records, charges=unit_history.implicit_charges(snapshots.get(ws, {}).get("cards") or (), records), dismissals=dismissals.get(ws, ()), links=links, stacks=stack_parent.evidence(
                snapshots.get(ws, {}).get("cards") or (), facts.builds, gates.get(ws, ()), facts.meta.get("change_gates") or (), remotes, runs))
    done = specialists.with_reviews(batch, registry, trail_conn=tconn, kanban_conn=kconn, index=index,
                                    repos={ws: sorted(_card_repos(f.cards)) for ws, f in batch.items()})
    if reviewed is not None:
        reviewed.update({ws: what for ws, (_, what) in done.items()})
    return {ws: project_view(facts) for ws, (facts, _) in done.items()}


def _retry_repo(registry: Mapping[str, Any], meta: Mapping[str, Any], policies: dict[str, Policy]) -> RetryRepo:
    """The workstream repository's registry entry (with its ``slug``), Retry limit and mode, as the Build guard reads."""
    return *_repo_limit(registry, _policy(registry, meta.get("repo"), policies)[2]), meta.get("mode")


def _repo_limit(registry: Mapping[str, Any], slug: Optional[str]) -> tuple[Optional[dict[str, Any]], Optional[int]]:
    entry = dict(registry[slug], slug=slug) if slug is not None else None
    return entry, config.resolve_repo_max_retries(entry)


def _registry() -> Mapping[str, Any]:
    try:
        return config.list_repos()
    except (ValueError, OSError) as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc


def load_views(session_id: Optional[str] = None, only: Optional[str] = None) -> list[WorkstreamView]:
    """`project_view` pairs of every in-scope workstream (`load_scope`)."""
    return load_scope(session_id, only).views


def needs_you_total(workstream: str) -> int:
    """The served ``needs_you_count`` of one workstream (``0`` when it has no live card); `StoreUnavailableError`
    when a store cannot be read."""
    return sum(int(detail["needs_you_count"]) for detail, _facts in load_views(only=workstream))


class FocusRead(NamedTuple):
    """The chat-session part of a `ScopeRead` (`ScopeRead` field names, so either feeds `inbox.build_inbox`)."""

    names: frozenset[str]  # `metrics.scope_workstream_ids` of the session
    views: list[WorkstreamView]
    running_count: int
    loose_replies: list[dict[str, Any]]


class ScopeRead(NamedTuple):
    views: list[WorkstreamView]
    running_count: int  # `metrics.scope_running_count`: workstream-less running cards included
    loose_replies: list[dict[str, Any]]  # `loose_replies` of the scope's workstream-less cards (none with ``only``)
    flagged: Optional[list[dict[str, Any]]]  # every open `trail --audit` row (`ledger.flagged_on`), the views' audits included; ``None`` with ``only``: not read
    focus: Optional[FocusRead] = None  # chat ``focus_session``'s scope from the same read, when one is given
    versions: tuple[tuple[str, Hashable], ...] = ()  # ``(name, memo version)`` of each of ``views``: equal, same views
    mark: Optional[Watermark] = None  # the watermark the read was taken at (before any of its store reads)


def load_scope(session_id: Optional[str] = None, only: Optional[str] = None,
               focus_session: Optional[str] = None, unreadable_trail_absent: bool = False) -> ScopeRead:
    """`project_view` pairs of every in-scope workstream with a live card (all, or chat ``session_id``'s; just
    ``only`` when given), memoized per workstream, plus the scope's running card count, the reply facts of its
    workstream-less needs-input cards (`loose_replies`, unmemoized) and every open audit row (``None`` with ``only``,
    which audits that Workstream's rows alone), all from one read;
    with ``focus_session`` the same read also serves that chat session's scope (`FocusRead`).
    `StoreUnavailableError` (never an empty or partial result) when `kanban.db`, `trail.db` or `repos.json` is
    unreadable, including any ``sqlite3.Error`` mid-read; ``unreadable_trail_absent`` reads a `trail.db` that holds no
    readable Decision Trail as absent instead (`watermark.open_trail`: the `/v2` Workstream reads).

    Every store read (watermark, scope, versions, runs, cards, governing trail, audit) goes through one `kanban.db`
    and one `trail.db` connection inside one read snapshot each, so a concurrent writer never mixes revisions and a
    memo entry always holds the state its key versions. The key: the workstream's ``k``/``t`` version, the exact
    rows anchoring it, both stores' file identities and resolved paths (a same-path recreation reusing low ids
    misses), the policy / repos fingerprints, the exact gate snapshot files and `summaries.db` rows the workstream
    read (`_grain_versions`: another workstream's gate or summary write keeps it cached), the state each remote base
    its Publish rests on reads as now (`publish_bases.versions`: a change or expiry re-keys only those), the digest of the
    specialist reviews it decided, re-decided for its exact targets per read (`specialists.review_versions`: a
    round, rostered Card or countersign of the same target in any workstream re-keys it), the host roots, the
    newest delivery of its Repository when that has a fork (`delivery.release_tokens`), the
    workstream's owner gates (`owner_gate_reads.gate_tokens`: its plan's files and its open merge-only questions, which
    another workstream's admission can close), its open audit rows (a correction anywhere in the trail that closes one re-keys it) and the
    workstream's active live Mechanical Verification progress (read once per request, already filtered for a dead
    writer or a stale snapshot, and the same read the projection uses), so a live run's start, update, clear or
    expiry re-keys it at once; never the global maxima, so an unrelated workstream's change keeps this one cached.

    Commits neither change nor restart the read (`watermark.pin_kanban`), and it leaves no sidecar file behind; when a
    store was replaced meanwhile (`StoreChangedError`) the whole read is discarded and redone, `READ_ATTEMPTS` times.

    shortcut: arena manifests are not in the memo key, so they refresh with the workstream's next card / trail
    change; add them to the watermark if they must be live."""
    for _ in range(READ_ATTEMPTS - 1):
        try:
            return _load_once(session_id, only, focus_session, unreadable_trail_absent)
        except StoreChangedError:
            continue
    try:
        return _load_once(session_id, only, focus_session, unreadable_trail_absent)
    except StoreChangedError as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc


def _scope_names(kconn: Optional[sqlite3.Connection], session_id: Optional[str], only: Optional[str]) -> list[str]:
    names = _slugs(metrics.scope_workstream_ids(kconn, session_id)) if kconn is not None else []
    return [n for n in names if only is None or n == only]


def _scope_extras(kconn: Optional[sqlite3.Connection], tconn: Optional[sqlite3.Connection], session_id: Optional[str],
                  only: Optional[str], roots: tuple[str, ...], registry: Mapping[str, Any]
                  ) -> tuple[int, list[dict[str, Any]]]:
    """``(running card count, workstream-less reply facts)`` of one scope (no replies with ``only``)."""
    if kconn is None:
        return 0, []
    held = metrics.scope_loose_held_cards(kconn, session_id) if only is None else []
    loose = loose_replies(held, load_blocks(kconn, tconn, held, registry), roots) if held else []
    return metrics.scope_running_count(kconn, session_id), loose


def _flagged(tconn: Optional[sqlite3.Connection], registry: Mapping[str, Any], mark: Watermark, path: str,
             token: str, fresh: Optional[list[Entry]] = None) -> list[dict[str, Any]]:
    """`ledger.flagged_on`, shared by every read of the same `trail.db` file state and registry (concurrent cold reads
    compute it once). ``token`` is the store's `_stat_token` taken before it was opened; it is in the version, so a
    value an immutable read computed while the file changed under it is only ever shared with readers that opened
    the same, since-changed file (their own `StoreChangedError` discards it). A file that already changed after
    ``token`` is read unshared. The version also carries the newest row, its anchor and the row count (a deletion
    below the newest row), the redaction prefixes and the registered slugs. A value this call computed is appended
    to ``fresh`` (persisted once the read publishes)."""
    if tconn is None or not has_table(tconn, "decisions") or _stat_token(Path(path)) != token:
        return ledger.flagged_on(tconn, registry)
    count = int(tconn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0])
    lin = mark.lineage()
    version = (token, mark.t, lin["ta"], count, tuple(ledger.path_prefixes(registry)), tuple(sorted(registry)))
    key = (FLAGGED, path, lin["ti"])

    def compute() -> list[dict[str, Any]]:
        value = ledger.flagged_on(tconn, registry)
        if fresh is not None:
            fresh.append(Entry(key, version, None, value))
        return value

    flagged: list[dict[str, Any]] = memo.get_or_compute(key, version, compute)
    return flagged


# Batch name of the `GET /status` ``unresolved_attention`` shares a cold read decides (never a workstream slug).
_STATUS_SHARES = ""


def _scope_reads(kconn: Optional[sqlite3.Connection], tconn: Optional[sqlite3.Connection], mark: Watermark,
                 session_id: Optional[str], only: Optional[str], focus_session: Optional[str]) -> tuple[Any, ...]:
    """``(names, focused, names_all, versions, anchors)`` of one scope at ``mark`` (a pure function of the two read
    snapshots): the workstreams, their ``k``/``t`` versions and each one's anchoring rows (see `load_scope`)."""
    names = _scope_names(kconn, session_id, only)
    focused = _scope_names(kconn, focus_session, only) if focus_session is not None else None
    names_all = sorted({*names, *(focused or ())})
    maxima = workstream_maxima(kconn, names_all, until_k=mark.k, until_t=mark.t, trail_conn=tconn)
    kanchors = kanban_anchors(kconn, (maxima[n][0] for n in names_all))
    tanchors = trail_anchors(tconn, (maxima[n][1] or 0 for n in names_all))
    return (names, focused, names_all, {n: format_version(*maxima[n]) for n in names_all},
            {n: (kanchors[maxima[n][0]], tanchors[maxima[n][1] or 0]) for n in names_all})


def _scope(kconn: Optional[sqlite3.Connection], tconn: Optional[sqlite3.Connection], mark: Watermark,
           scope_key: tuple[Any, ...], tokens: tuple[str, str]) -> tuple[Any, ...]:
    """`_scope_reads` of ``scope_key``, memoized by both stores' `_stat_token` taken before they were opened (the
    `_flagged` rule: a file that already moved since is read unshared, and a value a torn immutable read stored is
    only ever met by readers of the same since-changed file). Only the plain global scope is stored (one entry);
    session, focus and single-workstream scopes are only coalesced, so they never evict views."""
    _, paths, _, session_id, only, focus_session = scope_key

    def read() -> tuple[Any, ...]:
        return _scope_reads(kconn, tconn, mark, session_id, only, focus_session)

    if (session_id, only, focus_session) != (None, None, None) \
            or (_stat_token(Path(paths[0])), _stat_token(Path(paths[1]))) != tokens:
        return memo.coalesce(("v2_scope", *scope_key), read)
    scope: tuple[Any, ...] = memo.get_or_compute(("v2_scope", *scope_key[1:]), (mark, tokens), read)
    return scope


def _store_header(kconn: Optional[sqlite3.Connection], tconn: Optional[sqlite3.Connection],
                  identities: tuple[str, str]) -> Optional[Header]:
    """The persisted-store `Header` of this process and its two stores (schema cookies read inside their snapshots,
    `store_identities`)."""
    cookies = tuple(int(c.execute("PRAGMA schema_version").fetchone()[0]) if c is not None else None
                    for c in (kconn, tconn))
    return store.header((cookies[0], cookies[1]), identities)


def _load_once(session_id: Optional[str], only: Optional[str], focus_session: Optional[str] = None, unreadable_trail_absent: bool = False) -> ScopeRead:
    paths = (os.path.realpath(resolve_kanban_db_path()), os.path.realpath(trail.trail_db_path()))
    fresh_views: dict[str, WorkstreamView] = {}
    fresh_extra: list[Entry] = []  # other freshly computed entries persisted with the views
    try:
        identities, tokens = store_identities(), (_stat_token(Path(paths[0])), _stat_token(Path(paths[1])))
        token = tokens[1]
        with memo.Batch[str]() as batch:
            with pin_kanban() as kconn, pin_trail(unreadable_trail_absent) as tconn, read_snapshot(kconn), trail.read_trail_snapshot(tconn):
                mark = watermark_on(kconn, tconn, identities)
                head = _store_header(kconn, tconn, identities)
                restore(head)  # once per process and home: persisted entries enter the memo under their stored versions
                registry = _registry()  # read after the "r" fingerprint: a later change re-keys the next request
                roots = host_roots(registry)
                grain = (mark.fingerprints()["g"], _stat_token(summaries.summaries_db_path()))  # before any gate / summary read
                flagged = _flagged(tconn, registry, mark, paths[1], token, fresh_extra) if only is None else None
                audited = ledger.flagged_on(tconn, registry, only) if flagged is None else flagged  # one Workstream's: never shared
                # Concurrent reads of one exact store state (watermark, paths, scope) share one scope read.
                scope_key = (mark, paths, roots, session_id, only, focus_session)
                names, focused, names_all, versions, anchors = _scope(kconn, tconn, mark, scope_key, tokens)
                fp, lin = mark.fingerprints(), mark.lineage()
                extra = (fp["c"], fp["r"], lin["ki"], lin["ti"], paths, roots)
                live, audits, specs = metrics.read_live_check_progress(names_all), ledger.audit_by_workstream(audited), spec_inputs(names_all)
                questions = owner_gate_reads.load_questions(tconn, registry)
                gate_tokens = owner_gate_reads.gate_tokens(names_all, registry, questions)
                released = delivery.release_tokens(tconn, names_all, registry)
                bases: dict[str, Hashable] = {
                    n: (versions[n], *anchors[n], extra, json.dumps(live[n], sort_keys=True) if live.get(n) else "[]",
                        json.dumps(audits[n], sort_keys=True, default=str) if audits.get(n) else "[]", specs[n][1], gate_tokens[n], released.get(n))
                    for n in names_all}
                grained, published = _grain_versions(bases, grain), publish_bases.load(registry)
                based = publish_bases.versions(grained, published)
                index = specialists.rosters(tconn, identity=lin["ti"], upto=mark.t,
                                            anchor=lambda rowid: trail_anchor(tconn, rowid))
                final = specialists.review_versions(based, registry, store=mark, trail_conn=tconn, kanban_conn=kconn,
                                                    index=index)
                shares: dict[str, metrics.StatusShare] = {}
                reviewed: dict[str, specialists.Reviewed] = {}

                def compute(own: list[str]) -> dict[str, Any]:
                    names_own = [n for n in own if n != _STATUS_SHARES]
                    out: dict[str, Any] = _project_grained(names_own, bases, grained, grain, lambda o, reads: _project_batch(
                        o, registry, versions, roots, kconn, tconn, live, audits, index, reads, shares, specs, reviewed, published, questions)) \
                        if kconn is not None and names_own else {}
                    fresh_views.update(out)
                    if _STATUS_SHARES in own and shares:  # published with the views: only a clean read stores it
                        out[_STATUS_SHARES] = MappingProxyType(dict(shares))
                        fresh_extra.append(Entry(status_shares_key(paths), status_version(mark), None, dict(shares)))
                    return out

                batch.claim({**{n: ((VIEW, n), final[n]) for n in names_all},
                             _STATUS_SHARES: (status_shares_key(paths), status_version(mark))}, compute)
                (running, loose), focus_extras = copy.deepcopy(memo.coalesce(("v2_scope_extras", *scope_key), lambda: (
                    _scope_extras(kconn, tconn, session_id, only, roots, registry),
                    _scope_extras(kconn, tconn, focus_session, only, roots, registry) if focused is not None else None)))
            # Both snapshots closed unchanged: written before the batch publishes, so its coalesced readers wait
            # for the write instead of contending with it (the store never raises). A view whose specialist state
            # keyed it (``final`` differs from its grain version) is never persisted: only views read where no review
            # can apply and no Publish rests on a remote observation are restored on restart.
            persist(head, publish_bases.persistable(fresh_views), final, fresh_extra)
    except StoreChangedError:
        raise
    except (sqlite3.Error, OSError) as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc
    cached = batch.values  # stored only once both snapshots closed unchanged; waited-on names included
    for name, done in reviewed.items():  # likewise recorded only from a clean read
        specialists.record_reviews(name, based[name], final[name], done)
        publish_bases.record(name, grained[name], based[name], fresh_views[name], published)
    specialists.keep_rosters(lin["ti"], mark.t, lin["ta"], index)  # `lin["ta"]`: `trail_anchor` of ``mark.t``
    focus = None if focused is None or focus_extras is None else \
        FocusRead(frozenset(focused), [cached[n] for n in focused if n in cached], *focus_extras)
    return ScopeRead([cached[n] for n in names if n in cached], running, loose, flagged, focus,
                     tuple((n, final[n]) for n in names if n in cached), mark)
