"""`/v2` workstream read model: `GET /v2/workstreams` summaries and `GET /v2/workstreams/{workstream}` unit detail.

Humble Object. The pure core (`project_workstream`, `summary_of`, `page_summaries` and their helpers) folds one
workstream's already-loaded live cards, `GET /cards` meta, governing trail rows, run timers and registry facts into
the detail payload; the list summary is a slice of that same detail, so list and detail agree by construction. Unit
states, holds, panels, countersigns, receipts and publish eligibility come from `metrics.workstream_summary` (never
re-decided here). `load_scope` is the thin shell: ONE `mode=ro` `kanban.db` connection and ONE `trail.db`
connection, each inside one read snapshot, serve the watermark, scope, versions, run timers, ``start_workstream``
titles and the batched `thread_cards` read of the workstreams whose version is not memoized yet.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import sqlite3
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Optional, Sequence

from .. import metrics, summaries, trail
from ..config import config
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN,
    chunked_in_query,
    read_snapshot,
    resolve_kanban_db_path,
)
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY, duration_or_none, scrub_public
from ..metrics.workstream_summary import (
    PANEL_SEVERITY,
    can_publish,
    chrono_key,
    completion_durations,
    countersign_target,
    design_awaiting,
    is_superseded_verdict,
    local_target_landed,
    norm_phase,
    publish_target,
    strip_tags,
    ts_seconds,
    unit_gate_snapshot,
    unit_head,
    unit_change,
    unit_rounds,
    verdict_tone,
    workstream_projection,
)
from ..repos.forge import change_url, repo_forge_id
from . import actions, ledger, memo, taxonomy
from .served import TITLE_MAX_CHARS, served_text
from .watermark import (
    STORE_UNAVAILABLE,
    StoreChangedError,
    StoreUnavailableError,
    format_version,
    has_table,
    kanban_anchor,
    open_kanban,
    open_trail,
    store_identities,
    trail_anchor,
    watermark_on,
    workstream_maxima,
)

Card = Mapping[str, Any]
Policy = tuple[str, Optional[str], Optional[str]]  # (effective merge_policy, merge_method, registered repo slug)

STATUSES: tuple[str, ...] = tuple(code for code, _ in taxonomy.WORKSTREAM_STATUSES)
STATUS_LABELS: dict[str, str] = dict(taxonomy.WORKSTREAM_STATUSES)
STATUS_TONES: dict[str, str] = {"needs_you": "warn", "attention": "bad", "in_progress": "info", "waiting": "muted",
                                "done": "ok"}
UNIT_STAGES: tuple[tuple[str, str], ...] = taxonomy.STAGES[1:]  # build .. merge_gate (Define/Design is framing)
STAGE_STATES: tuple[str, ...] = ("pending", "running", "pass", "fail", "warn", "skipped")
SCOPES: tuple[str, ...] = ("global", "session")
LIST_PARAMS: tuple[str, ...] = ("scope", "session_id", "limit", "before", "status", "repo", "focus_session")
LIMIT_DEFAULT, LIMIT_MAX = 50, 200
READ_ATTEMPTS = 3  # an idle store checkpointed under an immutable read is re-read, then fails closed (503)
_CURSOR_MAX_CHARS = 512
_LIMIT_RE = re.compile(r"[1-9][0-9]{0,2}")
_CARD_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_PENDING_STATUSES = frozenset({"running", "ready", "todo"})
# Fail-closed verdict fold of one phase in one round: reject > inconclusive > any other non-pass verdict > pass.
_VERDICT_SEVERITY: dict[Optional[str], int] = {"reject": 3, "warn": 2, None: 1, "pass": 0}
_CARD_STAGE = {"running": "running", "done": "pass", "blocked": "fail", "triage": "fail"}
_CHECK_STAGE = {"pass": "pass", "fail": "fail", "pending": "pending", "skipped": "skipped", "running": "running",
                "queued": "running"}
_DONE_STATES = frozenset({"done", "merged", "countersigned"})
STATUS_LINE_MAX = 80
_KIND_LABELS: dict[str, str] = dict(taxonomy.INBOX_KINDS)
_STAGE_LABELS: dict[str, str] = dict(UNIT_STAGES)
_FRAMING_LABELS: dict[str, str] = {code: label for code, label in taxonomy.CARD_PHASES_LABELS
                                   if code in ("define", "design")}
_AI_TALLIES: tuple[tuple[str, str], ...] = (("verify-code", "Code"), ("verify-behavior", "Behavior"))


# --- pure helpers ---------------------------------------------------------------------------------------------


def _ms(seconds: Any) -> Optional[int]:
    """Epoch seconds (a finite positive number or an ISO-8601 string) as integer epoch milliseconds."""
    value = ts_seconds(value=seconds) if not isinstance(seconds, bool) else None
    return int(value * 1000) if value is not None and 0 < value < 1e13 else None


def _card_id(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and _CARD_ID_RE.fullmatch(value) else None


def workstream_title(workstream: str, name: Any, start_why: Any, cards: Sequence[Card],
                     roots: Sequence[str] = ()) -> str:
    """Never a truncated slug: the ready `summaries.db` name, else the ``start_workstream`` ``why`` first line, else
    the earliest Define card title without its ``[tag]`` prefix, else the slug (served whole up to 200 chars)."""
    why = start_why.strip().splitlines()[0] if isinstance(start_why, str) and start_why.strip() else None
    defines = sorted((c for c in cards if norm_phase(c) == "define"), key=chrono_key)
    define = strip_tags(defines[0].get("title")) if defines else None
    for candidate in (name, why, define):
        title = served_text(candidate, TITLE_MAX_CHARS, roots)
        if title:
            return title
    return workstream


def vendor_of(card: Card, roots: Sequence[str] = ()) -> dict[str, Optional[str]]:
    """``{vendor, model_short}``: the card's server-inferred vendor (`config.infer_model_vendor`, panel stamp first)
    and its model id after the last ``/``."""
    model = card.get("model")
    short = model.strip().rsplit("/", 1)[-1] if isinstance(model, str) else None
    return {"vendor": served_text(card.get("vendor"), 40, roots), "model_short": served_text(short, 80, roots)}


def _epoch(value: Any) -> Optional[float]:
    return float(value) if type(value) in (int, float) and 0 < value < 1e11 else None


def run_timer(runs: Sequence[tuple[Any, Any]], running: bool) -> tuple[Optional[int], Optional[int]]:
    """``(active_seconds, anchor_epoch_ms)`` of one card from its ``(started_at, ended_at)`` runs: the floored sum of
    its closed runs (``None`` when no run started) and, for a running card, the start of its open run (clients add
    ``now - anchor`` so a memoized value never goes stale). An open run of a card that is not running counts 0."""
    total, seen, anchor = 0.0, False, None
    for started, ended in runs:
        start, end = _epoch(started), _epoch(ended)
        if start is None:
            continue
        seen = True
        if end is not None:
            total += max(0.0, end - start)
        elif running:
            anchor = int(start * 1000)
    return (int(total) if seen else None), anchor


# --- unit detail ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class WorkstreamFacts:
    """Everything `project_workstream` reads, already loaded (no I/O in the core)."""

    workstream: str
    cards: list[dict[str, Any]]
    meta: Mapping[str, Any]
    arenas: list[Mapping[str, Any]] = field(default_factory=list)
    start_why: Optional[str] = None
    timers: Mapping[str, tuple[Optional[int], Optional[int]]] = field(default_factory=dict)
    merge_policy: str = "ask"  # these 3: the `Policy` of the workstream repository (``meta["repo"]``)
    merge_method: Optional[str] = None
    registered_repo: Optional[str] = None  # registry slug of the workstream repository
    changes: Mapping[tuple[str, int], Mapping[str, Any]] = field(default_factory=dict)
    version: str = "k0"
    repo_policies: Mapping[str, Policy] = field(default_factory=dict)  # lowercase unit repo -> its `Policy`
    host_roots: tuple[str, ...] = ()  # absolute host prefixes no served text may contain
    block_reasons: Mapping[str, Any] = field(default_factory=dict)  # card id -> latest `blocked` event reason
    audit: Sequence[Mapping[str, Any]] = ()  # this workstream's open `trail --audit` rows (`ledger.flagged_on`)
    gate_targets: Sequence[Mapping[str, Any]] = ()  # `metrics.open_gate_targets` of the workstream's remote Changes


def _stage(stage: str, label: str, status: str, started: Optional[int] = None,
           ended: Optional[int] = None) -> dict[str, Any]:
    """One `StageV2`; a pair whose end precedes its start is served as both ``None`` (never a negative span)."""
    if started is not None and ended is not None and ended < started:
        started = ended = None
    return {"stage": stage, "label": label, "status": status, "started_ms": started, "ended_ms": ended}


def _build_stage(cards: Sequence[Card]) -> tuple[str, Optional[int], Optional[int]]:
    builds = [c for c in cards if norm_phase(c) == "build"]
    if not builds:
        return "pending", None, None
    status = _CARD_STAGE.get(str(builds[-1].get("status")), "pending")
    ended = _ms(builds[-1].get("completed_at")) if status == "pass" else None
    return status, _ms(builds[0].get("created_at")), ended


def _verify_status(unit: Mapping[str, Any], verify: Sequence[Card]) -> str:
    if any(c.get("status") == "running" for c in verify):
        return "running"
    if unit["countersigned"]:
        return "warn"
    tones = {verdict_tone(c.get("verdict")) for c in verify if not is_superseded_verdict(c, unit["cards"])}
    if unit["panel_hold"] == "reject" or "reject" in tones or any(_CARD_STAGE.get(str(c.get("status"))) == "fail"
                                                                    for c in verify):
        return "fail"
    if unit["panel_hold"] == "inconclusive" or "warn" in tones:
        return "warn"
    done = all(c.get("status") == "done" for c in verify)
    return "pass" if done and not unit["panel_hold"] else "pending"


def _ai_stage(unit: Mapping[str, Any], rounds: Sequence[Sequence[Card]]) -> tuple[str, Optional[int], Optional[int]]:
    verify = [c for c in rounds[-1] if norm_phase(c) != "build"] if rounds else []
    if not verify:
        return ("skipped" if unit["merged"] else "pending"), None, None
    status = _verify_status(unit, verify)
    ends = [_ms(c.get("completed_at")) for c in verify]
    ended = max(e for e in ends if e is not None) if status != "running" and all(ends) else None
    return status, min((m for c in verify if (m := _ms(c.get("created_at")))), default=None), ended


def _gate_stage(unit: Mapping[str, Any], gate: Optional[Mapping[str, Any]]) -> str:
    if unit["merged"]:
        return "pass"
    if gate is None or gate["stale"]:
        return "pending"
    if gate["snapshot"].get("ok") is not True:
        return "warn"
    if gate["ci"] == "fail":
        return "fail"
    if gate["ci"] in ("running", "pending"):
        return "running"
    return "pass" if gate_green(gate) else "pending"


def gate_green(gate: Optional[Mapping[str, Any]]) -> bool:
    """A stored Merge Gate snapshot pinned to the unit's current head that the forge reports ready to merge."""
    return (gate is not None and not gate["stale"] and gate["snapshot"].get("ok") is True
            and gate["ci"] in ("pass", "none") and gate["snapshot"].get("ready_to_merge") is True)


def _receipt(unit: Mapping[str, Any]) -> Mapping[str, Any]:
    """The governing Mechanical Verification receipt of the unit (`unit_checks` ``receipt``), ``{}`` when none."""
    return _mapping(_mapping(unit["checks"]).get("receipt"))


def _mv_times(receipt: Mapping[str, Any]) -> tuple[Optional[int], Optional[int]]:
    """``(started_ms, ended_ms)`` of a recorded receipt: its recorded time, minus its wall ``duration_s`` when that is
    a finite number >= 0 shorter than ``ended`` in milliseconds (a huge ``1e308`` leaves ``started_ms`` ``None``);
    a live progress entry is not a recorded receipt (both ``None``)."""
    ended = None if receipt.get("live") is True else _ms(receipt.get("ts"))
    duration = duration_or_none(receipt.get("duration_s"))
    if ended is None or duration is None or duration * 1000 >= ended:
        return None, ended
    return ended - round(duration * 1000), ended


def _gate_ended(unit: Mapping[str, Any], gate: Optional[Mapping[str, Any]], status: str) -> Optional[int]:
    """The Merge Gate snapshot time once the gate settled (``pass`` / ``fail``) or the unit merged, else ``None``."""
    settled = status in ("pass", "fail") or unit["merged"]
    return _ms(_mapping(gate["snapshot"]).get("checked_at")) if gate is not None and settled else None


def stage_flow(unit: Mapping[str, Any], gate: Optional[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The unit's 4 stages (`taxonomy.STAGES` after Define/Design) with a `STAGE_STATES` status each; Mechanical
    Verification is timed by its receipt and the Merge Gate from the end of AI Verification to its settled snapshot."""
    cards = sorted(unit["cards"], key=chrono_key)
    checks = unit["checks"]
    mechanical = ("skipped" if unit["merged"] else "pending") if checks is None else \
        _CHECK_STAGE.get(str(checks.get("status")), "pending")
    (build, b_label), (mv, mv_label), (ai, ai_label), (mg, mg_label) = UNIT_STAGES
    ai_status, ai_started, ai_ended = _ai_stage(unit, unit_rounds(cards))
    gate_status = _gate_stage(unit, gate)
    return [
        _stage(build, b_label, *_build_stage(cards)),
        _stage(mv, mv_label, mechanical, *_mv_times(_receipt(unit))),
        _stage(ai, ai_label, ai_status, ai_started, ai_ended),
        _stage(mg, mg_label, gate_status, ai_ended, _gate_ended(unit, gate, gate_status)),
    ]


def featured_stage(flow: Sequence[Mapping[str, Any]]) -> str:
    """The stage a unit is shown at: the first ``running`` stage, else the first ``fail``, else the first ``warn``,
    else the furthest stage that is neither ``pending`` nor ``skipped``, else ``build``."""
    for status in ("running", "fail", "warn"):
        hit = next((s["stage"] for s in flow if s["status"] == status), None)
        if hit is not None:
            return str(hit)
    reached = [s["stage"] for s in flow if s["status"] not in ("pending", "skipped")]
    return str(reached[-1]) if reached else "build"


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


_CI_CELL = {"pass": ("ok", "Passed"), "none": ("ok", "No checks"), "fail": ("bad", "Failed"),
            "running": ("info", "Running"), "pending": ("info", "Running")}


def _gate_cells(snap: Mapping[str, Any], ci: str) -> list[dict[str, Optional[str]]]:
    """The CI, Reviews and Branch cells of a Merge Gate snapshot: a tone ``state`` and a ``value`` word each."""
    reviews, branch = _mapping(snap.get("reviews")), _mapping(snap.get("branch"))
    ci_tone, ci_word = _CI_CELL.get(ci, ("warn", None))
    review_tone, review_word = ("ok", "Approved") if reviews.get("clear_confirmed") is True else \
        ("warn", "Pending") if reviews.get("review_decision") == "REVIEW_REQUIRED" else \
        ("bad", "Changes requested") if reviews.get("approved") is False else ("warn", "Pending")
    branch_tone, branch_word = ("bad", "Conflicts") if branch.get("conflicts") is True else \
        ("warn", "Behind") if branch.get("behind") is True else \
        ("ok", "Up to date") if branch.get("mergeable") is True else ("muted", None)
    return [{"key": "ci", "label": "CI", "state": ci_tone, "value": ci_word},
            {"key": "reviews", "label": "Reviews", "state": review_tone, "value": review_word},
            {"key": "branch", "label": "Branch", "state": branch_tone, "value": branch_word}]


def merge_gate_view(unit: Mapping[str, Any], gate: Optional[Mapping[str, Any]], method: Optional[str]
                    ) -> Optional[dict[str, Any]]:
    if gate is None:
        return None
    snap = gate["snapshot"]
    return {"state": _gate_stage(unit, gate), "method": method, "head_sha": gate["head_sha"],
            "cells": _gate_cells(snap, gate["ci"]), "snapshot_ms": _ms(snap.get("checked_at")),
            "stale": gate["stale"] is True}


_URL_MAX_CHARS = 2048


def _https_url(value: Any, roots: Sequence[str]) -> Optional[str]:
    """A forge-reported ``https:`` link served whole (never clipped, never another scheme), else ``None``."""
    ok = isinstance(value, str) and value.startswith("https://") and len(value) <= _URL_MAX_CHARS
    return value if ok and served_text(value, _URL_MAX_CHARS, roots) == value else None


def _formal_rows(receipt: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The receipt's formal outcome as one ``Formal`` row, only when it records one."""
    status = receipt.get("formal_spec")
    if not isinstance(status, str) or not status:
        return []
    return [{"name": "Formal", "status": status,
             "duration_s": _mapping(receipt.get("check_group_durations")).get("formal")}]


def checks_view(unit: Mapping[str, Any], gate: Optional[Mapping[str, Any]] = None, roots: Sequence[str] = ()
                ) -> list[dict[str, Any]]:
    """``harness`` rows (path-free hook names and statuses) of the one repo-scoped, retry-filtered Mechanical
    Verification receipt the unit's stage was decided from (`unit_checks` ``receipt``), its ``formal`` outcome row,
    then ``ci`` rows of the forge checks in the unit's Merge Gate snapshot when it is pinned to the unit's current
    head (never a stale one). Each row carries its wall ``duration_seconds``; a CI row its forge ``https:`` link.
    shortcut: ``repro_command`` stays ``None`` because neither the public receipt nor a snapshot this projection
    reads carries hook commands; serve it once one does."""
    receipt = _receipt(unit)
    ci = _mapping(_mapping(gate["snapshot"]).get("ci")).get("checks") or () if gate and not gate["stale"] else ()
    rows = []
    for group, items in (("harness", receipt.get("hooks") or ()), ("formal", _formal_rows(receipt)), ("ci", ci)):
        for item in map(_mapping, items if isinstance(items, (list, tuple)) else ()):
            name = served_text(item.get("name"), 120, roots)
            if name:
                rows.append({"group": group, "name": name, "repro_command": None,
                             "url": _https_url(item.get("url"), roots) if group == "ci" else None,
                             "duration_seconds": duration_or_none(item.get("duration_s")),
                             "state": _CHECK_STAGE.get(str(item.get("status")), "pending")})
    return rows


def card_view(card: Card, timers: Mapping[str, tuple[Optional[int], Optional[int]]],
              roots: Sequence[str] = ()) -> dict[str, Any]:
    cid = _card_id(card.get("id")) or "unknown"
    active, anchor = timers.get(cid, (None, None))
    return {
        "id": cid, "phase": served_text(norm_phase(card), 40, roots),
        "title": served_text(strip_tags(card.get("title")), roots=roots) or cid,
        "status": served_text(card.get("status"), 40, roots) or "unknown",
        "verdict": served_text(card.get("verdict"), 40, roots), **vendor_of(card, roots), "active_seconds": active,
        "anchor_epoch_ms": anchor, "panel_id": _card_id(card.get("panel_id")),
    }


def round_verdicts(rnd: Sequence[Card], unit_cards: Sequence[Card], roots: Sequence[str] = ()) -> dict[str, str]:
    """``{verify phase: verdict}`` of one round, folded fail-closed per phase (`_VERDICT_SEVERITY`; the newest wins
    a tie): a passing lane never hides a rejecting or inconclusive lane of the same phase. Superseded verdicts
    (`is_superseded_verdict`) are left out."""
    out: dict[str, tuple[int, str]] = {}
    for card in sorted(rnd, key=chrono_key):
        verdict = served_text(card.get("verdict"), 40, roots)
        phase = str(norm_phase(card))
        if phase == "build" or not verdict or is_superseded_verdict(card, unit_cards):
            continue
        severity = _VERDICT_SEVERITY[verdict_tone(verdict)]
        if severity >= out.get(phase, (-1, ""))[0]:
            out[phase] = (severity, verdict)
    return {phase: verdict for phase, (_, verdict) in out.items()}


def rounds_view(cards: Sequence[Card], timers: Mapping[str, tuple[Optional[int], Optional[int]]],
                roots: Sequence[str] = ()) -> list[dict[str, Any]]:
    """Every round oldest first with its cards, fail-closed verdict per verify phase and integer wall duration; each
    round's verdicts fold only its own cards (a same-round rerun supersedes, a later round never erases them)."""
    out = []
    for index, rnd in enumerate(unit_rounds(cards), start=1):
        started = min((m for c in rnd if (m := _ms(c.get("created_at")))), default=None)
        ends = [_ms(c.get("completed_at")) if c.get("status") == "done" else None for c in rnd]
        ended = max(e for e in ends if e is not None) if ends and all(ends) else None
        out.append({"index": index, "started_ms": started, "ended_ms": ended,
                    "duration_seconds": (ended - started) // 1000 if started and ended and ended >= started else None,
                    "verdicts": round_verdicts(rnd, rnd, roots), "cards": [card_view(c, timers, roots) for c in rnd]})
    return out


def _panel_rank(panel: Mapping[str, Any]) -> int:
    """`PANEL_SEVERITY` of a panel's consensus; an unknown consensus ranks as ``inconclusive`` (fail closed)."""
    return PANEL_SEVERITY.get(str(panel.get("consensus")), PANEL_SEVERITY["inconclusive"])


def served_panel_id(unit: Mapping[str, Any], panels: Mapping[str, Mapping[str, Any]]) -> Optional[str]:
    """The id of the panel `panel_view` serves (the most severe active one), else ``None``."""
    known = [p for p in unit["panel_ids"] if p in panels and _card_id(p)]
    return max(known, key=lambda p: _panel_rank(panels[p]), default=None)


def panel_view(unit: Mapping[str, Any], panels: Mapping[str, Mapping[str, Any]], roots: Sequence[str] = ()
               ) -> Optional[dict[str, Any]]:
    """The unit's most severe active panel (reject > inconclusive > pending > pass; the first listed on a tie)."""
    pid = served_panel_id(unit, panels)
    if pid is None:
        return None
    panel = panels[pid]
    lanes = [c for c in unit["cards"] if c.get("panel_id") == pid]
    return {"id": pid, "consensus": str(panel["consensus"]), "has_disagreement": panel["has_disagreement"] is True,
            "dissent_lead": served_text(panel.get("dissent_lead"), roots=roots),
            "lanes": [{"card_id": _card_id(c.get("id")) or "unknown", "phase": served_text(norm_phase(c), 40, roots),
                       "status": served_text(c.get("status"), 40, roots) or "unknown",
                       "verdict": served_text(c.get("verdict"), 40, roots), **vendor_of(c, roots)} for c in lanes]}


def change_view(unit: Mapping[str, Any], facts: WorkstreamFacts) -> Optional[dict[str, Any]]:
    """``{forge, change_id, url, head_sha}`` of a PR unit (forge / URL from the registry) or a local unit's branch."""
    if unit["kind"] == "pr" and unit["number"] is not None:
        hit = facts.changes.get((str(unit["repo"]).lower(), unit["number"])) or {}
        return {"forge": hit.get("forge"), "change_id": unit["number"], "url": hit.get("url"),
                "head_sha": unit_head(unit["cards"])}
    if unit["kind"] != "local":
        return None
    heads = [t[2] for c in sorted(unit["cards"], key=chrono_key) if (t := publish_target(c))]
    branch = served_text(str(unit["key"])[len("local:"):], 200, facts.host_roots)
    return {"forge": "local", "change_id": branch, "url": None, "head_sha": heads[-1] if heads else None} \
        if branch else None


# --- actions --------------------------------------------------------------------------------------------------


def land_block_reason(unit: Mapping[str, Any], gate: Optional[Mapping[str, Any]], merge_policy: str
                      ) -> Optional[str]:
    """Why the unit cannot be landed from here, else ``None`` (verified or its failing round countersigned by the
    owner, Merge Gate green at head, policy ``ask``)."""
    if unit["state"] not in ("done", "countersigned"):
        return f"The unit is not ready to land ({unit['badge']})."
    if gate is None:
        return "No Merge Gate snapshot at the unit's head yet."
    if gate["stale"]:
        return "The Merge Gate snapshot is not pinned to the unit's current head."
    if not gate_green(gate):
        return "The Merge Gate is not green."
    if merge_policy != "ask":
        return "merge_policy is auto: Factonio lands this change itself."
    return None


def unit_policy(unit: Mapping[str, Any], facts: WorkstreamFacts) -> Policy:
    """The `Policy` of the unit's own repository (`WorkstreamFacts.repo_policies`); the workstream repository's only
    when the unit names none or that same repository; an unresolved other repository lands nothing (no method)."""
    repo = unit.get("repo")
    want = repo.strip().lower() if isinstance(repo, str) else ""
    if want in facts.repo_policies:
        return facts.repo_policies[want]
    home = facts.meta.get("repo")
    if not want or (isinstance(home, str) and want == home.strip().lower()):
        return facts.merge_policy, facts.merge_method, facts.registered_repo
    return "ask", None, None


def _land(unit: Mapping[str, Any], gate: Optional[Mapping[str, Any]], facts: WorkstreamFacts) -> list[dict[str, Any]]:
    head = unit_head(unit["cards"])
    merge_policy, method, slug = unit_policy(unit, facts)
    if unit["kind"] != "pr" or unit["number"] is None or not head or method is None:
        return []
    return [actions.land_change_action(
        repo=slug or str(unit["repo"]), change_id=unit["number"], expected_head_sha=head, method=method,
        workstream=facts.workstream, disabled_reason=land_block_reason(unit, gate, merge_policy))]


def _publish(unit: Mapping[str, Any], cards: Sequence[Card], facts: WorkstreamFacts, panels: Any
             ) -> list[dict[str, Any]]:
    if unit["state"] != "human":
        return []
    for card in sorted(unit["cards"], key=chrono_key, reverse=True):
        target = publish_target(card)
        if target and can_publish(card, cards, panels) and not local_target_landed(card, unit.get("merged_prs", ())):
            return [actions.publish_change_action(
                repo=target[0], branch=target[1], expected_head_sha=target[2],
                title=served_text(unit["title"], 256, facts.host_roots) or target[1], workstream=facts.workstream,
                card_id=_card_id(card.get("id")))]
    return []


def retry_round(cards: Sequence[Card]) -> Optional[int]:
    """The 1-based round index of a unit's automatic Build retry that is queued or running, else ``None``."""
    rounds = unit_rounds(cards)
    last = rounds[-1][0] if len(rounds) > 1 else None
    return len(rounds) if last is not None and norm_phase(last) == "build" and last.get("status") in \
        _PENDING_STATUSES else None


def max_rounds(max_retries: Any) -> Optional[int]:
    """``1 + max_retries`` when ``max_retries`` is an integer >= 0 (never a bool), else ``None``."""
    return 1 + max_retries if type(max_retries) is int and max_retries >= 0 else None


def retry_reason(round_index: int, max_retries: Any) -> str:
    total = max_rounds(max_retries)
    return f"Retry {round_index}{'' if total is None else f' of {total}'} is running"


def retry_view(cards: Sequence[Card], max_retries: Any) -> Optional[dict[str, Optional[int]]]:
    """``{round, max_rounds}`` of the unit's queued or running Build retry (`retry_round`), else ``None``."""
    index = retry_round(cards)
    return None if index is None else {"round": index, "max_rounds": max_rounds(max_retries)}


def _change_slug(repo: str, facts: WorkstreamFacts) -> Optional[str]:
    """Registered slug of a Change's own repository (a local unit's ``repo`` is empty, so `unit_policy` of the unit
    would fall back to the workstream repository), else ``None``."""
    return unit_policy({"repo": repo}, facts)[2] if repo.strip() else None


def _countersign(unit: Mapping[str, Any], facts: WorkstreamFacts, panels: Any) -> list[dict[str, Any]]:
    """Countersign of the unit's settled, uncountersigned failing round (`countersign_target`, whatever its badge),
    pinned to the registered slug of the target's repository (none when it is unregistered); while a Build retry is
    queued or running it pins the previous rounds and is disabled."""
    if unit["countersigned"]:
        return []
    retry = retry_round(unit["cards"])
    rounds = unit_rounds(unit["cards"])[:-1] if retry is not None else [unit["cards"]]
    target = countersign_target(unit["key"], [c for rnd in rounds for c in rnd], panels)
    slug = _change_slug(target["repo"], facts) if target is not None else None
    if target is None or slug is None:
        return []
    reason = retry_reason(retry, facts.meta.get("max_retries")) if retry is not None else None
    return [actions.countersign_action(
        repo=slug, change_id=target["change_id"], expected_head_sha=target["head_sha"],
        verify_card_ids=target["verify_card_ids"], panel_id=target["panel_id"], workstream=facts.workstream,
        disabled_reason=reason)]


def _revoke(unit: Mapping[str, Any], facts: WorkstreamFacts) -> list[dict[str, Any]]:
    """Revoke of the unit's countersign, pinned to the registered slug of the covered Change's repository (none when
    unregistered) and that Change (`unit_change`: a PR number or a branch)."""
    cid = _card_id(unit["countersign_id"])
    change = unit_change(str(unit["key"]), unit["cards"]) if unit["countersigned"] else None
    slug = _change_slug(change[0], facts) if change is not None else None
    if cid is None or change is None or slug is None:
        return []
    return [actions.revoke_countersign_action(repo=slug, change_id=change[1], countersign_id=cid)]


def _refresh_gate(unit: Mapping[str, Any], facts: WorkstreamFacts) -> list[dict[str, Any]]:
    """Refresh of the unit's open numbered remote Change (`WorkstreamFacts.gate_targets`: registered on GitHub /
    GitLab, not local-only, not merged), pinned to the unit's head when it has one."""
    repo = str(unit.get("repo") or "").strip().lower()
    for target in facts.gate_targets if unit["kind"] == "pr" else ():
        if target["change_id"] == unit["number"] and not target.get("merged") and repo in (
                str(target["repo"]).strip().lower(), str(target["repo_slug"]).strip().lower()):
            return [actions.refresh_gate_action(slug=str(target["repo_slug"]), change_id=unit["number"],
                                                expected_head_sha=unit_head(unit["cards"]), workstream=facts.workstream)]
    return []


def _recheck_panel(unit: Mapping[str, Any], facts: WorkstreamFacts, panels: Any) -> list[dict[str, Any]]:
    """Re-check of the panel `panel_view` serves (none when its id is not one `POST /panels/evaluate` accepts)."""
    pid = served_panel_id(unit, panels)
    if pid is None or not actions.PANEL_ID_RE.fullmatch(pid):
        return []
    return [actions.recheck_panel_action(panel_id=pid, workstream=facts.workstream)]


def unit_actions(unit: Mapping[str, Any], gate: Optional[Mapping[str, Any]], facts: WorkstreamFacts,
                 panels: Any) -> list[dict[str, Any]]:
    """The unit's `ActionV2` list: land, publish, countersign (disabled while a Build retry runs), revoke, refresh
    gate and re-check panel; none once merged."""
    if unit["merged"]:
        return []
    return [*_land(unit, gate, facts), *_publish(unit, facts.cards, facts, panels), *_countersign(unit, facts, panels),
            *_revoke(unit, facts), *_refresh_gate(unit, facts), *_recheck_panel(unit, facts, panels)]


def design_actions(facts: WorkstreamFacts, trail_rows: Any) -> list[dict[str, Any]]:
    """Approve / request revision of every design card awaiting the owner (`design_awaiting`)."""
    out: list[dict[str, Any]] = []
    for card in sorted(facts.cards, key=chrono_key):
        if design_awaiting(card, facts.cards, trail_rows):
            cid = _card_id(card.get("id"))
            out += [actions.approve_design_action(workstream=facts.workstream, card_id=cid),
                    actions.request_design_revision_action(workstream=facts.workstream, card_id=cid)]
    return out


# --- workstream status ----------------------------------------------------------------------------------------


def unit_timers(cards: Sequence[Card], timers: Mapping[str, tuple[Optional[int], Optional[int]]]
                ) -> dict[str, Any]:
    """Integer ``active_seconds`` (closed runs) and ``wall_seconds`` (``0`` before any run / completion), every open
    run start of the unit's running cards as ``live_anchors_ms`` (ascending; parallel lanes each count) and
    ``anchor_epoch_ms`` (the earliest, else ``None``): live active time = ``active_seconds + sum(now - a)``, exactly
    the sum of the unit's card timers."""
    stamped = [{**c, "active_duration_seconds": timers.get(str(c.get("id")), (None, None))[0]} for c in cards]
    wall, active = completion_durations(stamped, [])
    anchors = sorted(a for c in cards if (a := timers.get(str(c.get("id")), (None, None))[1]) is not None)
    return {"active_seconds": active or 0, "wall_seconds": wall or 0, "anchor_epoch_ms": anchors[0] if anchors else None,
            "live_anchors_ms": anchors}


def awaits_reply(card: Card) -> bool:
    """The `/v2` reply predicate: a ``blocked`` or ``triage`` needs-input card (`needs_input` keeps the v1
    ``blocked``-only rule of the collapsed header)."""
    return card.get("status") in ("blocked", "triage") and card.get("block_kind") == "needs_input"


def needs_you_counts(units: Sequence[Mapping[str, Any]], cards: Sequence[Card], trail_rows: Any
                     ) -> dict[str, int]:
    """Per inbox kind, this workstream's items that need the owner: replies to needs-input cards outside landed
    units, designs awaiting approval, publishable and land-ready units, and settled failing rounds the owner can
    countersign now (an enabled ``countersign``: none while a Build retry runs or a lane is still open)."""
    settled = {id(c) for u in units if u["merged"] for c in u["cards"]}
    actions_by_kind = [a for u in units for a in u["actions"] if a["enabled"]]
    return {
        "reply_blocked": sum(1 for c in cards if awaits_reply(c) and id(c) not in settled),
        "approve_design": sum(1 for c in cards if design_awaiting(c, cards, trail_rows)),
        "publish_change": sum(1 for u in units if u["state"] == "human"),
        "land_change": sum(1 for a in actions_by_kind if a["kind"] == "land_change"),
        "review_rejection": sum(1 for a in actions_by_kind if a["kind"] == "countersign"),
    }


NEEDS_YOU_KINDS: tuple[str, ...] = ("reply_blocked", "approve_design", "publish_change", "land_change",
                                    "review_rejection")  # live human gates only; an audit finding is never one


def workstream_status(summary: Mapping[str, Any], units: Sequence[Mapping[str, Any]], needs: Mapping[str, int]) -> str:
    """5-state status, highest first: ``needs_you`` (a live human gate: reply, design awaiting, publish, land-ready or
    an enabled countersign) > ``attention`` (unresolved reject / block / inconclusive or a held unit) >
    ``in_progress`` (a running card or live check) > ``waiting`` (CI wait, queued, planned units not spawned,
    defined-only) > ``done``."""
    if any(needs.get(k) for k in NEEDS_YOU_KINDS):
        return "needs_you"
    if summary["state"] == "attention":
        return "attention"
    if summary["running_count"] or summary["has_live_checks"] or any(u["state"] == "running" for u in units):
        return "in_progress"
    planned = summary.get("planned_units")
    unplanned = type(planned) is int and planned > len(units)
    if summary["closed"] or (units and summary["state"] == "completed" and not unplanned):
        return "done"
    return "waiting"


def _arena_view(arena: Mapping[str, Any], roots: Sequence[str] = ()) -> Optional[dict[str, Any]]:
    aid = _card_id(arena.get("arena_id"))
    if aid is None:
        return None
    candidates = arena.get("candidates")
    return {"arena_id": aid, "title": served_text(arena.get("title"), roots=roots),
            "status": served_text(arena.get("status"), 40, roots) or "unknown",
            "target": served_text(arena.get("target"), 40, roots) or "define",
            "created_ms": _ms(arena.get("created_at")), "candidate_count": len(candidates)
            if isinstance(candidates, list) else 0}


def _tally(states: Sequence[Any], done: str) -> Optional[str]:
    """``n/m``: ``n`` of the ``m`` served rows in state ``done``; ``None`` without rows."""
    return f"{sum(1 for s in states if s == done)}/{len(states)}" if states else None


def _last_round(unit: Mapping[str, Any], phase: str) -> list[Mapping[str, Any]]:
    """The served cards of one phase in the unit's latest round."""
    rounds = unit["rounds"]
    return [c for c in rounds[-1]["cards"] if c["phase"] == phase] if rounds else []


def _stage_tally(unit: Mapping[str, Any]) -> list[str]:
    """The tally parts of the featured stage: the Build card's ``model_short``, ``Harness n/m`` (passed harness
    checks), ``Code n/m · Behavior n/m`` (finished lanes of the latest round) or ``CI n/m`` (passed CI checks)."""
    stage = unit["featured_stage"]
    if stage == "build":
        builds = _last_round(unit, "build")
        return [builds[-1]["model_short"]] if builds and builds[-1]["model_short"] else []
    if stage == "ai_verification":
        return [f"{word} {t}" for phase, word in _AI_TALLIES
                if (t := _tally([c["status"] for c in _last_round(unit, phase)], "done"))]
    group, word = ("harness", "Harness") if stage == "mechanical_verification" else ("ci", "CI")
    tally = _tally([c["state"] for c in unit["checks"] if c["group"] == group], "pass")
    return [f"{word} {tally}"] if tally else []


def _need_label(unit: Mapping[str, Any], kind: str) -> str:
    """The inbox-kind label of a needs-you item; a land item names its Change number (``Land #352``)."""
    change = unit["change"]
    if kind == "land_change" and change is not None and type(change["change_id"]) is int:
        return f"Land #{change['change_id']}"
    return _KIND_LABELS.get(kind, unit["badge"])


def status_line(unit: Mapping[str, Any], item: Optional[Mapping[str, Any]] = None) -> str:
    """The served phase sentence of a unit detail (non-blank, at most `STATUS_LINE_MAX` chars), first match: its
    needs-you inbox ``item`` -> the kind label; a being-handled ``item`` -> its ``context``; ``gate_wait`` ->
    ``Waiting on CI · CI n/m``; ``running`` -> ``<featured stage label> · <tally>`` (`_stage_tally`); ``queued`` /
    ``merged``; else the unit ``badge``."""
    state = unit["state"]
    if item is not None:
        line = _need_label(unit, item["kind"]) if item["needs_you"] else item["context"] or _KIND_LABELS[item["kind"]]
    elif state == "gate_wait":
        line = " · ".join(["Waiting on CI", *_stage_tally({**unit, "featured_stage": "merge_gate"})])
    elif state == "running":
        line = " · ".join([_STAGE_LABELS[unit["featured_stage"]], *_stage_tally(unit)])
    else:
        line = {"queued": "Queued", "merged": "Merged"}.get(state, unit["badge"])
    return served_text(line, STATUS_LINE_MAX) or served_text(unit["badge"], STATUS_LINE_MAX) or state


def unit_need(item: Optional[Mapping[str, Any]]) -> Optional[dict[str, str]]:
    """``{item_id, kind}`` of a needs-you inbox item, else ``None``."""
    return {"item_id": item["id"], "kind": item["kind"]} if item is not None and item["needs_you"] else None


def with_attention(detail: Mapping[str, Any], unit_items: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """``detail`` with each unit's ``need`` and `status_line` decided by its first inbox item in ``unit_items``
    (unit key -> item, needs-you first: `inbox.workstream_refs`, which the caller builds; this module never imports
    `inbox`); a unit without one keeps its own."""
    return {**detail, "units": [u if (item := unit_items.get(u["key"])) is None else
                                {**u, "need": unit_need(item), "status_line": status_line(u, item)}
                                for u in detail["units"]]}


def _unit_detail(unit: Mapping[str, Any], facts: WorkstreamFacts, panels: Any) -> dict[str, Any]:
    gate = unit_gate_snapshot(unit, facts.meta.get("change_gates"))
    flow, roots = stage_flow(unit, gate), facts.host_roots
    key = served_text(unit["key"], roots=roots)
    detail = {
        "key": key or "unit", "title": served_text(unit["title"], TITLE_MAX_CHARS, roots) or key or "Unit",
        "state": unit["state"], "spine": [s["status"] for s in flow], "badge": unit["badge"], "tone": unit["tone"],
        "change": change_view(unit, facts), "featured_stage": featured_stage(flow),
        "fast_path": _receipt(unit).get("blackbox_mode") == BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY,
        "retry": retry_view(unit["cards"], facts.meta.get("max_retries")),
        "stage_flow": flow, "checks": checks_view(unit, gate, roots),
        "merge_gate": merge_gate_view(unit, gate, unit_policy(unit, facts)[1]),
        "rounds": rounds_view(unit["cards"], facts.timers, roots), "panel": panel_view(unit, panels, roots),
        "countersign": {"id": _card_id(unit["countersign_id"]) or "unknown", "panel_id": unit["covered_panel_id"]}
        if unit["countersigned"] else None,
        "actions": unit["actions"], **unit_timers(unit["cards"], facts.timers), "need": None,
    }
    return {**detail, "status_line": status_line(detail)}


def block_reason(card: Card, reasons: Mapping[str, Any], roots: Sequence[str] = ()) -> Optional[str]:
    """The served block reason of a card: its latest `blocked` event reason (what `kanban block --reason` records),
    else the card's own reason field; barrier-scrubbed (`scrub_public`, then dropped) with host paths redacted."""
    raw = reasons.get(str(card.get("id")))
    raw = raw if isinstance(raw, str) and raw.strip() else card.get("block_reason")
    return served_text(ledger.redactor(roots)(scrub_public(raw)), roots=roots) if isinstance(raw, str) else None


def attention_facts(facts: WorkstreamFacts, unit_rows: Sequence[Mapping[str, Any]], trail_rows: Any
                    ) -> dict[str, list[dict[str, Any]]]:
    """What the inbox reads beyond the detail, oldest first: the needs-input cards outside landed units (``reply``,
    with their `block_reason`), the designs awaiting the owner (``designs``) and the open audit rows (``audit``,
    served as ``audit_count``, never needs-you); plus the Merge Gate refresh targets ``POST /v2/refresh`` kicks
    (``gate_targets``)."""
    roots = facts.host_roots
    settled = {id(c) for u in unit_rows if u["merged"] for c in u["cards"]}
    owner = {id(c): u["key"] for u in unit_rows for c in u["cards"]}

    def view(card: Card) -> dict[str, Any]:
        return card_fact(card, roots, _unit_key(owner.get(id(card)), roots))

    ordered = sorted(facts.cards, key=chrono_key)
    return {"reply": [{**view(c), "reason": block_reason(c, facts.block_reasons, roots)}
                      for c in ordered if awaits_reply(c) and id(c) not in settled],
            "designs": [view(c) for c in ordered if design_awaiting(c, facts.cards, trail_rows)],
            "audit": [dict(row) for row in facts.audit], "gate_targets": [dict(t) for t in facts.gate_targets]}


def card_fact(card: Card, roots: Sequence[str], unit_key: Optional[str] = None) -> dict[str, Any]:
    """``{card_id, created_ms, title, unit_key}`` of one attention card, served text scrubbed."""
    return {"card_id": _card_id(card.get("id")), "created_ms": _ms(card.get("created_at")),
            "title": served_text(strip_tags(card.get("title")), TITLE_MAX_CHARS, roots), "unit_key": unit_key}


def loose_replies(cards: Sequence[Card], reasons: Mapping[str, Any], roots: Sequence[str] = ()
                  ) -> list[dict[str, Any]]:
    """The ``reply`` facts (`attention_facts` shape, ``unit_key`` ``None``) of workstream-less cards, oldest first."""
    return [{**card_fact(c, roots), "reason": block_reason(c, reasons, roots)}
            for c in sorted(cards, key=chrono_key) if awaits_reply(c)]


def _unit_key(key: Any, roots: Sequence[str]) -> Optional[str]:
    """A unit key exactly as `_unit_detail` serves it (``None`` for a card outside every unit)."""
    return None if key is None else served_text(key, roots=roots) or "unit"


WorkstreamView = tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]  # (detail payload, `attention_facts`)


def project_workstream(facts: WorkstreamFacts) -> dict[str, Any]:
    """The full `GET /v2/workstreams/{workstream}` payload of one workstream (pure)."""
    return project_view(facts)[0]


def project_view(facts: WorkstreamFacts) -> WorkstreamView:
    """``(detail, attention facts)`` of one workstream from one `workstream_projection` (pure)."""
    rows = facts.meta.get("governing_trail")
    summary, units, panels = workstream_projection(facts.workstream, facts.cards, facts.meta, rows,
                                                   arenas=facts.arenas)
    unit_rows = [{**u, "merged_prs": summary["merged_prs"], "actions": unit_actions(
        u, unit_gate_snapshot(u, facts.meta.get("change_gates")), facts, panels)} for u in units]
    needs = needs_you_counts(unit_rows, facts.cards, rows)
    status = workstream_status(summary, unit_rows, needs)
    planned = summary.get("planned_units")
    detail = {
        "workstream": facts.workstream,
        "title": workstream_title(facts.workstream, facts.meta.get("display_name"), facts.start_why, facts.cards,
                                  facts.host_roots),
        "repo": served_text(summary["repo"], roots=facts.host_roots),
        "mode": served_text(summary["mode"], 40, facts.host_roots), "status": status,
        "status_label": STATUS_LABELS[status], "tone": STATUS_TONES[status], "framing": summary["framing"],
        "units": [_unit_detail(u, facts, panels) for u in unit_rows],
        "planned_units": planned if type(planned) is int and planned >= 0 else None,
        "done_units": sum(1 for u in units if u["is_complete"] or u["merged"] or u["state"] in _DONE_STATES),
        "running_count": int(summary["running_count"]), "needs_you_count": sum(needs.values()),
        "audit_count": len(facts.audit),
        "latest_activity_ms": _ms(summary["latest_activity_at"]), "created_ms": _ms(summary["created_at"]),
        "version": facts.version,
        "arenas": [a for a in (_arena_view(x, facts.host_roots) for x in facts.arenas) if a is not None],
        "framing_cards": framing_cards(facts, unit_rows), "actions": design_actions(facts, rows),
    }
    return detail, attention_facts(facts, unit_rows, rows)


def unit_card_ids(detail: Mapping[str, Any], unit_key: str) -> frozenset[str]:
    """The card ids of the served unit ``unit_key`` of one `project_workstream` payload (every round's cards), else
    empty."""
    return frozenset(c["id"] for u in detail["units"] if u["key"] == unit_key for r in u["rounds"] for c in r["cards"]
                     if _card_id(c["id"]))


def framing_cards(facts: WorkstreamFacts, unit_rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """`card_view` of every Define / Design card outside every unit, oldest first."""
    owned = {id(c) for u in unit_rows for c in u["cards"]}
    return [card_view(c, facts.timers, facts.host_roots) for c in sorted(facts.cards, key=chrono_key)
            if norm_phase(c) in ("define", "design") and id(c) not in owned]


SUMMARY_KEYS: tuple[str, ...] = (
    "workstream", "title", "repo", "mode", "status", "status_label", "tone", "framing", "planned_units", "done_units",
    "running_count", "needs_you_count", "audit_count", "latest_activity_ms", "created_ms", "version",
)


UNIT_SUMMARY_KEYS: tuple[str, ...] = ("key", "title", "state", "spine", "badge", "tone", "change", "featured_stage",
                                      "status_line", "active_seconds", "live_anchors_ms", "need")


def framing_active(cards: Sequence[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """The newest running Define / Design card of the served ``framing_cards`` as ``{phase, label, vendor,
    model_short, active_seconds, anchor_epoch_ms}``, else ``None``."""
    running = [c for c in cards if c["status"] == "running" and c["phase"] in _FRAMING_LABELS]
    if not running:
        return None
    card = running[-1]
    return {"phase": card["phase"], "label": _FRAMING_LABELS[card["phase"]], "vendor": card["vendor"],
            "model_short": card["model_short"], "active_seconds": card["active_seconds"] or 0,
            "anchor_epoch_ms": card["anchor_epoch_ms"]}


def summary_of(detail: Mapping[str, Any], needs: Sequence[Mapping[str, Any]],
               framing_need: Optional[Mapping[str, Any]] = None, in_session: Optional[bool] = None) -> dict[str, Any]:
    """The list summary: the detail's summary fields with units cut to `UNIT_SUMMARY_KEYS`, plus ``needs`` (the
    first needs-you inbox items) and ``framing_need`` (the first needs-you item outside every unit), both from
    `inbox.workstream_refs`, which the caller builds: this module never imports `inbox`; `framing_active` and the
    caller's ``in_session`` (``None`` without a focused session)."""
    return {**{k: detail[k] for k in SUMMARY_KEYS}, "needs": [dict(n) for n in needs],
            "framing_need": dict(framing_need) if framing_need is not None else None,
            "framing_active": framing_active(detail["framing_cards"]), "in_session": in_session,
            "units": [{k: u[k] for k in UNIT_SUMMARY_KEYS} for u in detail["units"]]}


# --- list query & keyset paging (pure) ------------------------------------------------------------------------


@dataclass(frozen=True)
class ListQuery:
    scope: str = "global"
    session_id: Optional[str] = None
    limit: int = LIMIT_DEFAULT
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
    limit = params.get("limit", str(LIMIT_DEFAULT))
    if not _LIMIT_RE.fullmatch(limit) or int(limit) > LIMIT_MAX:
        raise ValueError(f"limit must be an integer 1..{LIMIT_MAX}.")
    status = params.get("status")
    if status is not None and status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}.")
    return ListQuery(scope, session, int(limit), decode_page_cursor(params["before"]) if "before" in params else None,
                     status, _registered_full_name(params["repo"], registry) if "repo" in params else None,
                     parse_focus(params, scope))


def _registered_full_name(slug: str, registry: Mapping[str, Any]) -> str:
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


def _stat_token(path: Path) -> str:
    """``os.stat`` token of a SQLite file and its WAL; an empty WAL (a reader just opened it) reads as absent."""
    parts = []
    for p in (path, Path(f"{path}-wal")):
        try:
            st = os.stat(p)
        except (FileNotFoundError, NotADirectoryError):
            st = None
        parts.append(f"{st.st_ino}:{st.st_size}:{st.st_mtime_ns}" if st is not None and st.st_size else "0")
    return "|".join(parts)


def _slugs(names: Sequence[str]) -> list[str]:
    out = []
    for name in names:
        try:
            out.append(validate_workstream_slug(name))
        except ValueError:
            continue
    return out


def _runs(conn: sqlite3.Connection, names: Sequence[str]) -> dict[str, list[tuple[Any, Any]]]:
    rows = chunked_in_query(conn, "SELECT r.task_id, r.started_at, r.ended_at FROM task_runs r JOIN tasks t ON "
                            f"t.id = r.task_id WHERE t.{KANBAN_WORKSTREAM_COLUMN} IN ({{placeholders}}) ORDER BY r.id",
                            list(names))
    out: dict[str, list[tuple[Any, Any]]] = {}
    for row in rows:
        out.setdefault(str(row[0]), []).append((row[1], row[2]))
    return out


def _start_whys(conn: Optional[sqlite3.Connection], names: Sequence[str]) -> dict[str, str]:
    if conn is None or not names or conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = "
                                                 "'decisions'").fetchone() is None:
        return {}
    col = trail.workstream_column(conn, "decisions")
    rows = chunked_in_query(conn, f"SELECT {col}, why FROM decisions WHERE decision = 'start_workstream' AND {col} "
                            "IN ({placeholders}) ORDER BY ts DESC, rowid DESC", list(names))
    return {str(r[0]): r[1] for r in rows if isinstance(r[1], str)}  # newest first, so the earliest row wins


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
        hit = _registry_entry(registry, pr["repo"])
        entry = dict(hit[1], slug=hit[0]) if hit else None
        try:
            forge: Optional[str] = repo_forge_id(entry)
        except ValueError:
            forge = None
        url = change_url(entry, pr["number"]) if entry else None
        out[(pr["repo"].lower(), pr["number"])] = {"forge": forge, "url": url}
    return out


def _policy(registry: Mapping[str, Any], repo: Any) -> Policy:
    """``(effective merge_policy, merge_method or None when invalid, registered slug)`` of one repository."""
    hit = _registry_entry(registry, repo)
    entry = dict(hit[1], slug=hit[0]) if hit else None
    try:
        method: Optional[str] = config.resolve_merge_method(repo=entry) if entry else config.resolve_merge_method()
    except ValueError:
        method = None
    return config.resolve_merge_policy(repo=entry), method, hit[0] if hit else None


def _card_repos(cards: Sequence[Card]) -> set[str]:
    """Every repository a card's ``pr`` / ``local_target`` names (the unit repositories `unit_policy` looks up)."""
    out = set()
    for card in cards:
        for target in (card.get("pr"), card.get("local_target")):
            repo = target.get("repo") if isinstance(target, Mapping) else None
            if isinstance(repo, str) and repo.strip():
                out.add(repo.strip())
    return out


def host_roots(registry: Mapping[str, Any]) -> tuple[str, ...]:
    """Absolute host prefixes no served text may contain: the active and root `HERMES_HOME` and every registered
    checkout ``path``, each as given (``~`` expanded) and resolved, without a trailing separator."""
    raw: list[Any] = [os.environ.get("HERMES_HOME"), str(config.get_root_hermes_home_path())]
    raw += [entry.get("path") for entry in registry.values() if isinstance(entry, Mapping)]
    roots: set[str] = set()
    for value in raw:
        if isinstance(value, str) and value.strip():
            path = os.path.expanduser(value.strip())
            roots.update(r for p in (path, os.path.realpath(path)) if len(r := p.rstrip("/\\")) > 1)
    return tuple(sorted(roots))


def _block_reasons(conn: sqlite3.Connection, cards: Sequence[Card]) -> dict[str, Any]:
    """``{card id: reason}`` of the latest ``blocked`` / ``block_loop_detected`` event of every blocked or triaged
    card: where `kanban block --reason` records the reason (``tasks.result`` stays empty)."""
    ids = sorted({str(c.get("id")) for c in cards if c.get("status") in ("blocked", "triage")})
    if not ids or not has_table(conn, "task_events"):
        return {}
    rows = chunked_in_query(conn, "SELECT task_id, payload FROM task_events WHERE id IN (SELECT MAX(id) FROM "
                            "task_events WHERE kind IN ('blocked', 'block_loop_detected') AND task_id IN "
                            "({placeholders}) GROUP BY task_id)", ids)
    out = {}
    for row in rows:
        try:
            payload = json.loads(row[1]) if isinstance(row[1], (str, bytes)) else None
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            out[str(row[0])] = payload.get("reason")
    return out


def audit_by_workstream(flagged: Sequence[Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
    """The `ledger.flagged_on` rows grouped by their valid workstream slug (rows without one are global-only)."""
    out: dict[str, list[Mapping[str, Any]]] = {}
    for row in flagged:
        name = row.get("workstream")
        for slug in _slugs([name] if isinstance(name, str) else []):
            out.setdefault(slug, []).append(row)
    return out


def _facts(ws: str, result: Mapping[str, Any], registry: Mapping[str, Any], whys: Mapping[str, str],
           runs: Mapping[str, list[tuple[Any, Any]]], version: str, roots: tuple[str, ...],
           reasons: Mapping[str, Any], audit: Sequence[Mapping[str, Any]]) -> Optional[WorkstreamFacts]:
    cards = [c for c in result.get("cards") or () if isinstance(c, dict) and c.get("workstream") == ws]
    if not cards:
        return None
    meta = (result.get("workstreams") or {}).get(ws) or {}
    policy, method, slug = _policy(registry, meta.get("repo"))
    timers = {str(c["id"]): run_timer(runs.get(str(c["id"]), []), c.get("status") == "running") for c in cards}
    arenas = [a for a in result.get("arenas") or () if isinstance(a, Mapping) and a.get("workstream") == ws]
    return WorkstreamFacts(ws, cards, meta, arenas, whys.get(ws), timers, policy, method, slug,
                           _changes(cards, registry), version,
                           {repo.lower(): _policy(registry, repo) for repo in _card_repos(cards)}, roots, reasons,
                           audit, metrics.open_gate_targets(meta, metrics.change_gate_targets(cards, registry)))


def _project_batch(names: list[str], registry: Mapping[str, Any], versions: Mapping[str, str],
                   roots: tuple[str, ...], kconn: sqlite3.Connection, tconn: Optional[sqlite3.Connection],
                   live: Mapping[str, list[dict[str, Any]]], audits: Mapping[str, Sequence[Mapping[str, Any]]]
                   ) -> dict[str, WorkstreamView]:
    """Project ``names`` over the request's open stores (each already inside its read snapshot), its one live
    Mechanical Verification progress read ``live`` and its open audit rows ``audits``."""
    result = metrics.thread_cards(resolve_kanban_db_path(), workstreams=names, conn=kconn, trail_conn=tconn,
                                  live_checks=live)
    whys, runs = _start_whys(tconn, names), _runs(kconn, names)
    reasons = _block_reasons(kconn, [c for c in result.get("cards") or () if isinstance(c, dict)])
    out = {}
    for ws in names:
        facts = _facts(ws, result, registry, whys, runs, versions[ws], roots, reasons, audits.get(ws, ()))
        if facts is not None:
            out[ws] = project_view(facts)
    return out


def _registry() -> Mapping[str, Any]:
    try:
        return config.list_repos()
    except (ValueError, OSError) as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc


def load_views(session_id: Optional[str] = None, only: Optional[str] = None) -> list[WorkstreamView]:
    """`project_view` pairs of every in-scope workstream (`load_scope`)."""
    return load_scope(session_id, only).views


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
    flagged: list[dict[str, Any]]  # every open `trail --audit` row (`ledger.flagged_on`), the views' audits included
    focus: Optional[FocusRead] = None  # chat ``focus_session``'s scope from the same read, when one is given


def load_scope(session_id: Optional[str] = None, only: Optional[str] = None,
               focus_session: Optional[str] = None) -> ScopeRead:
    """`project_view` pairs of every in-scope workstream with a live card (all, or chat ``session_id``'s; just
    ``only`` when given), memoized per workstream, plus the scope's running card count, the reply facts of its
    workstream-less needs-input cards (`loose_replies`, unmemoized) and every open audit row, all from one read;
    with ``focus_session`` the same read also serves that chat session's scope (`FocusRead`).
    `StoreUnavailableError` (never an empty or partial result) when `kanban.db`, `trail.db` or `repos.json` is
    unreadable, including any ``sqlite3.Error`` mid-read.

    Every store read (watermark, scope, versions, runs, cards, governing trail, audit) goes through one `kanban.db`
    and one `trail.db` connection inside one read snapshot each, so a concurrent writer never mixes revisions and a
    memo entry always holds the state its key versions. The key: the workstream's ``k``/``t`` version, the exact
    rows anchoring it, both stores' file identities and resolved paths (a same-path recreation reusing low ids
    misses), the policy / gate / repos / summaries fingerprints, the host roots, the workstream's open audit rows (a
    correction anywhere in the trail that closes one re-keys it) and the workstream's active live Mechanical
    Verification progress (read once per request, already filtered for a dead writer or a stale snapshot, and the
    same read the projection uses), so a live run's start, update, clear or expiry re-keys it at once; never the
    global maxima, so an unrelated workstream's change keeps this one cached.

    An idle store is read ``immutable=1`` (no sidecar file is left behind); when a writer changed it before the reads
    finished (`StoreChangedError`) the whole read is discarded and redone, up to `READ_ATTEMPTS` times.

    shortcut: arena manifests are not in the memo key, so they refresh with the workstream's next card / trail
    change; add them to the watermark if they must be live."""
    for _ in range(READ_ATTEMPTS - 1):
        try:
            return _load_once(session_id, only, focus_session)
        except StoreChangedError:
            continue
    try:
        return _load_once(session_id, only, focus_session)
    except StoreChangedError as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc


def _scope_names(kconn: Optional[sqlite3.Connection], session_id: Optional[str], only: Optional[str]) -> list[str]:
    names = _slugs(metrics.scope_workstream_ids(kconn, session_id)) if kconn is not None else []
    return [n for n in names if only is None or n == only]


def _scope_extras(kconn: Optional[sqlite3.Connection], session_id: Optional[str], only: Optional[str],
                  roots: tuple[str, ...]) -> tuple[int, list[dict[str, Any]]]:
    """``(running card count, workstream-less reply facts)`` of one scope (no replies with ``only``)."""
    if kconn is None:
        return 0, []
    held = metrics.scope_loose_held_cards(kconn, session_id) if only is None else []
    loose = loose_replies(held, _block_reasons(kconn, held), roots) if held else []
    return metrics.scope_running_count(kconn, session_id), loose


def _load_once(session_id: Optional[str], only: Optional[str], focus_session: Optional[str] = None) -> ScopeRead:
    paths = (os.path.realpath(resolve_kanban_db_path()), os.path.realpath(trail.trail_db_path()))
    try:
        identities = store_identities()
        with open_kanban() as kconn, open_trail() as tconn, read_snapshot(kconn), trail.read_trail_snapshot(tconn):
            mark = watermark_on(kconn, tconn, identities)
            registry = _registry()  # read after the "r" fingerprint: a later change re-keys the next request
            roots = host_roots(registry)
            fp, lin = mark.fingerprints(), mark.lineage()
            extra = (fp["c"], fp["g"], fp["r"], _stat_token(summaries.summaries_db_path()), lin["ki"], lin["ti"],
                     paths, roots)
            names = _scope_names(kconn, session_id, only)
            focused = _scope_names(kconn, focus_session, only) if focus_session is not None else None
            names_all = sorted({*names, *(focused or ())})
            maxima = workstream_maxima(kconn, names_all, until_k=mark.k, until_t=mark.t, trail_conn=tconn)
            versions = {n: format_version(*maxima[n]) for n in names_all}
            live = metrics.read_live_check_progress(names_all)
            flagged = ledger.flagged_on(tconn, registry)
            audits = audit_by_workstream(flagged)
            keys = {n: (("v2_workstream", n), (versions[n], kanban_anchor(kconn, maxima[n][0]),
                                               trail_anchor(tconn, maxima[n][1] or 0), extra,
                                               json.dumps(live.get(n, []), sort_keys=True),
                                               json.dumps(audits.get(n, []), sort_keys=True, default=str)))
                    for n in names_all}
            cached = {n: hit[1] for n in names_all if (hit := memo.peek(*keys[n]))[0]}
            misses = [n for n in names_all if n not in cached]
            batch = _project_batch(misses, registry, versions, roots, kconn, tconn, live, audits) \
                if misses and kconn is not None else {}
            running, loose = _scope_extras(kconn, session_id, only, roots)
            focus_extras = _scope_extras(kconn, focus_session, only, roots) if focused is not None else None
    except StoreChangedError:
        raise
    except (sqlite3.Error, OSError) as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc
    for name in batch:
        cached[name] = memo.get_or_compute(*keys[name], partial(batch.__getitem__, name))
    focus = None if focused is None or focus_extras is None else \
        FocusRead(frozenset(focused), [cached[n] for n in focused if n in cached], *focus_extras)
    return ScopeRead([cached[n] for n in names if n in cached], running, loose, flagged, focus)
