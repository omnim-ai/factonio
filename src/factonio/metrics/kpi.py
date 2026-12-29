"""Factory KPIs over `kanban.db` + `trail.db`: phase durations, verification pass rates, rework, escapes,
Mechanical Checks tallies, and best-effort `metric_snapshots` capture (read-only on `kanban.db`).

Patchable seams (``record_metric_snapshot``, ``compute_metrics``, ``default_kanban_db_path``, ``query_decisions``,
``query_decisions_by_name``, ``summarize_trail``, ``summarize_metric_snapshots``, ``best_effort``, ``_open_ro``, ``logger``) are looked up on the
`metrics` facade at call time, so ``mock.patch("factonio.metrics.<name>")`` reaches them.
"""

from __future__ import annotations

import json
import sqlite3
import statistics
import sys
import time
from contextlib import closing, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Any, Mapping, Optional, Sequence

from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN, WORKSTREAM_SELECT, chunked_in_query, read_snapshot, resolve_kanban_db_path, table_columns,
)
from ..trail import BEST_EFFORT_BUDGET_S, query_decisions as _UNPATCHED_QUERY_DECISIONS
from ..foundation.validators import is_full_sha
from ..verification.panel import (
    PanelRoster,
    card_targets,
    card_verdict,
    classify_phase,
    panel_lane,
    panel_roster,
    parse_panel_tag,
    parse_unit_slug,
    summarize_panel,
    task_budgeted_runs,
    valid_mechanical_checks_receipt,
)
from ..verification.retry_charges import NO_RECORDS, RetryRecords, fold_retries
from ..foundation.vocabulary import (
    BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY,
    INCONCLUSIVE_VERDICTS,
    RANGE_SECONDS as RANGE_SECONDS,
    REJECT_VERDICTS,
    SPECIALIST_PHASE,
    VERIFY_PHASES,
    WORKER_PROFILE,
    canonical_or_legacy,
)
from .card_scope import read_retry_records


def _facade() -> ModuleType:
    """The `metrics` package facade: patchable seams resolve there at call time."""
    return sys.modules[__name__.rpartition(".")[0]]




def percentile(values: list[float], pct: float) -> Optional[float]:
    if not values:
        return None
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((pct / 100.0) * (len(s) - 1)))))
    return round(s[idx], 1)


def _since_iso(cutoff: Optional[float]) -> Optional[str]:
    return datetime.fromtimestamp(cutoff, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ") if cutoff is not None else None


def _trail_metrics(
    *, workstream: Optional[str], cutoff: Optional[float], trail_db: Optional[Path] = None
) -> dict[str, Any]:
    """Additive `trail` block summarizing `trail.db` decisions for the same workstream/range window."""
    since = _since_iso(cutoff)
    try:
        summary = _facade().summarize_trail(workstream=workstream, since=since, db_path=trail_db)
    except (sqlite3.Error, OSError):
        # An unreadable trail.db must not take down the Kanban KPIs it is appended to.
        summary = {}
    return {
        "decision_count": int(summary.get("total") or 0),
        "active_count": int(summary.get("active") or 0),
        "superseded_count": int(summary.get("superseded") or 0),
        "by_workstream": dict(summary.get("by_workstream") or {}),
        "by_phase": dict(summary.get("by_phase") or {}),
    }


def _history_metrics(*, workstream: Optional[str], trail_db: Optional[Path] = None) -> dict[str, Any]:
    """Additive `history` block: how many long-term `metric_snapshots` exist (all time) for ``workstream``."""
    try:
        summary = _facade().summarize_metric_snapshots(workstream=workstream, db_path=trail_db)
    except (sqlite3.Error, OSError, ValueError):
        # A missing or unreadable trail.db must not take down the Kanban KPIs.
        summary = {}
    return {"snapshot_count": int(summary.get("total") or 0), "latest_ts": summary.get("latest_ts")}


# `spawn_verify` evidence keys naming the Code Check / Behavior Check card: canonical first, then legacy.
_CODE_TASK_KEYS = ("verify_code_task_id", "verify_diff_task_id")
_BEHAVIOR_TASK_KEYS = ("verify_behavior_task_id", "verify_blackbox_task_id")
_BEHAVIOR_CARD_KEYS = ("behavior_card_id", "blackbox_card_id")


def _evidence_id(ev: Mapping[str, Any], keys: tuple[str, ...]) -> Any:
    """First non-``None`` evidence value among ``keys``."""
    return next((ev[key] for key in keys if ev.get(key) is not None), None)


def _spawn_verify_rows(*, workstream: Optional[str], since: Optional[str], trail_db: Optional[Path],
                       include_superseded: Optional[bool]) -> list[dict[str, Any]]:
    """The `spawn_verify` rows in scope, newest first (read-only; an unreadable trail has none)."""
    seams = _facade()
    try:
        if seams.query_decisions is _UNPATCHED_QUERY_DECISIONS:
            rows = seams.query_decisions_by_name("spawn_verify", workstream=workstream, phase="verify", since=since,
                                                 include_superseded=include_superseded, db_path=trail_db)
        else:  # a patched `query_decisions` seam keeps receiving the lookup
            rows = seams.query_decisions(workstream=workstream, phase="verify", since=since, limit=500,
                                         db_path=trail_db, include_superseded=include_superseded)
    except (sqlite3.Error, OSError, ValueError):
        return []
    return [r for r in rows if r.get("decision") == "spawn_verify"]


def _panel_rosters(rows: list[dict[str, Any]]) -> dict[str, PanelRoster]:
    """The recorded roster of each panel, from its newest `spawn_verify` row."""
    out: dict[str, PanelRoster] = {}
    for ev in (r.get("evidence") for r in rows):
        if isinstance(ev, Mapping) and isinstance(ev.get("panel_id"), str):
            out.setdefault(ev["panel_id"], panel_roster(ev))
    return out


def _mechanical_checks_rows(*, workstream: Optional[str], since: Optional[str], trail_db: Optional[Path]) -> list[dict[str, Any]]:
    """Active `spawn_verify` rows that replaced the Behavior Check card with Mechanical Checks only (read-only);
    each is its evidence plus the row's ``workstream`` under ``_row_workstream``."""
    rows = _spawn_verify_rows(workstream=workstream, since=since, trail_db=trail_db, include_superseded=False)
    out: list[dict[str, Any]] = []
    for r in rows:
        ev = r.get("evidence") or {}
        if (ev.get("blackbox_mode") in BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY
                and _evidence_id(ev, _BEHAVIOR_TASK_KEYS) is None):
            out.append({**ev, "_row_workstream": r.get("workstream")})
    return out


def _mechanical_checks_diff_cards(db_path: Path, rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The Code Check (``verify_code_task_id`` / ``verify_diff_task_id``) cards the rows name, by id (read-only;
    unreadable -> none, so fail closed)."""
    named = (_evidence_id(ev, _CODE_TASK_KEYS) for ev in rows)
    ids = sorted({tid for tid in named if isinstance(tid, str) and tid})
    conn = _facade()._open_ro(db_path) if ids else None
    if conn is None:
        return {}
    try:
        with closing(conn):
            found = chunked_in_query(conn, f"SELECT id, title, assignee, {WORKSTREAM_SELECT}, skills, body, result FROM tasks "
                                           "WHERE id IN ({placeholders})", ids)
    except sqlite3.Error:
        return {}
    return {str(r["id"]): dict(r) for r in found}


def _mechanical_checks_target_mode(ev: Mapping[str, Any]) -> Optional[str]:
    """``local`` / ``pr`` when the row names exactly one target kind consistent with ``target_mode``, else None."""
    has_local = ev.get("branch") is not None or ev.get("base_branch") is not None
    inferred = {(True, False): "local", (False, True): "pr"}.get((has_local, ev.get("pr_number") is not None))
    return inferred if ev.get("target_mode") in (None, inferred) else None


def _same_repo(ev: Mapping[str, Any], repo: Any) -> bool:
    want = ev.get("repo")
    return want is None or (isinstance(want, str) and isinstance(repo, str) and want.lower() == repo.lower())


def _local_target_matches(ev: Mapping[str, Any], local: Optional[dict[str, Any]]) -> bool:
    if local is None or not is_full_sha(ev.get("head_sha")):
        return False
    return ((ev.get("branch"), ev.get("base_branch")) == (local["branch"], local["base_branch"])
            and str(ev["head_sha"]).lower() == str(local["head_sha"]).lower() and _same_repo(ev, local.get("repo")))


_EXPECTED_HEAD_PREFIX = "- Expected HEAD SHA: `"


def card_expected_head(card: Mapping[str, Any]) -> Optional[str]:
    """The one full SHA (lowercased) the Diff card's ``- Expected HEAD SHA:`` stamp binds; missing, malformed or
    conflicting stamps -> None."""
    stamps = {line[len(_EXPECTED_HEAD_PREFIX):] for line in str(card.get("body") or "").splitlines()
              if line.startswith(_EXPECTED_HEAD_PREFIX)}
    value = stamps.pop() if len(stamps) == 1 else ""
    return value[:-1].lower() if value.endswith("`") and is_full_sha(value[:-1]) else None


def _pr_target_matches(ev: Mapping[str, Any], pr: Optional[dict[str, Any]], card: Mapping[str, Any]) -> bool:
    num, sha, expected = ev.get("pr_number"), ev.get("head_sha"), card_expected_head(card)
    if pr is None or isinstance(num, bool) or not isinstance(num, int):
        return False
    if expected is None or not is_full_sha(sha) or str(sha).lower() != expected:
        return False
    return num == pr["number"] and _same_repo(ev, pr.get("repo"))


def _mechanical_checks_row_verified(ev: Mapping[str, Any], diff_cards: Mapping[str, dict[str, Any]]) -> bool:
    """A Mechanical Checks row counts as a pass only with a valid receipt, no Black-Box card, and a target that matches the
    named ``verify-code`` card (same workstream) exactly, PR targets including the card's expected full HEAD SHA;
    anything else fails closed."""
    receipt = canonical_or_legacy(ev, "mechanical_checks_receipt", "layer_a_receipt")
    if not valid_mechanical_checks_receipt(receipt) or _evidence_id(ev, _BEHAVIOR_CARD_KEYS) is not None:
        return False
    card = diff_cards.get(str(_evidence_id(ev, _CODE_TASK_KEYS)))
    if card is None or classify_phase(card) != "verify-code":
        return False
    if ev.get("_row_workstream") and card.get("workstream") != ev.get("_row_workstream"):
        return False
    pr, local = card_targets(card, [])
    mode = _mechanical_checks_target_mode(ev)
    return (mode == "local" and _local_target_matches(ev, local)) or (mode == "pr" and _pr_target_matches(ev, pr, card))


def _in_assignee_scope(ev: Mapping[str, Any], diff_cards: Mapping[str, dict[str, Any]], assignee: str) -> bool:
    """A Mechanical Checks row belongs to ``assignee`` unless its named Diff card exists under another assignee; a missing
    card stays in scope so a tampered receipt still counts as ``inconclusive`` (fail closed)."""
    card = diff_cards.get(str(_evidence_id(ev, _CODE_TASK_KEYS)))
    return card is None or card.get("assignee") == assignee


def _apply_mechanical_checks_metrics(result: dict[str, Any], rows: list[dict[str, Any]],
                           diff_cards: Mapping[str, dict[str, Any]]) -> None:
    """Count each Mechanical-Checks-only row as a Behavior Check pass only when `_mechanical_checks_row_verified`, else `inconclusive`;
    additive ``mechanical_only`` (the verified count) appears only when such rows exist."""
    if not rows:
        return
    bb = result["verification"]["behavior"]
    passed = sum(1 for ev in rows if _mechanical_checks_row_verified(ev, diff_cards))
    bb["mechanical_only"] = passed
    bb["pass"] += passed
    bb["inconclusive"] += len(rows) - passed
    total = bb["pass"] + bb["reject"] + bb["inconclusive"]
    bb["pass_rate"] = round(bb["pass"] / total, 3) if total else None
    esc = result["escapes"]
    esc["verified_total"] = max(result["verification"]["code"]["pass"], bb["pass"])
    esc["escape_rate"] = round(esc["count"] / esc["verified_total"], 3) if esc["verified_total"] else None


def compute_metrics(
    db_path: Path,
    *,
    range_key: str = "30d",
    workstream: Optional[str] = None,
    assignee: str = WORKER_PROFILE,
    now: Optional[float] = None,
    trail_db: Optional[Path] = None,
) -> dict[str, Any]:
    """Compute phase durations, verification pass rates, rework, escape rate, trail and history counts."""
    result = _compute_kanban_metrics(db_path, range_key=range_key, workstream=workstream, assignee=assignee, now=now,
                                     trail_db=trail_db)
    window = RANGE_SECONDS[range_key]
    now_ts = float(now if now is not None else time.time())
    cutoff = (now_ts - window) if window is not None else None
    result["trail"] = _trail_metrics(workstream=workstream, cutoff=cutoff, trail_db=trail_db)
    rows = _mechanical_checks_rows(workstream=workstream, since=_since_iso(cutoff), trail_db=trail_db)
    diff_cards = _mechanical_checks_diff_cards(db_path, rows)
    rows = [ev for ev in rows if _in_assignee_scope(ev, diff_cards, assignee)]
    _apply_mechanical_checks_metrics(result, rows, diff_cards)
    result["history"] = _history_metrics(workstream=workstream, trail_db=trail_db)
    return result


def default_kanban_db_path(board: Optional[str] = None) -> Path:
    """Hermes's active `kanban.db` (honors ``HERMES_KANBAN_DB`` / boards); see `store_kanban.resolve_kanban_db_path`."""
    return resolve_kanban_db_path(board)


def capture_metrics_snapshot(
    db_path: Optional[Path] = None,
    *,
    source: str = "manual",
    range_key: str = "all",
    repo_slug: Optional[str] = None,
    workstream: Optional[str] = None,
    scope_to_workstream: bool = False,
    extra: Optional[Mapping[str, Any]] = None,
    trail_db: Optional[Path] = None,
    lock_budget_s: Optional[float] = BEST_EFFORT_BUDGET_S,
) -> Optional[dict[str, Any]]:
    """Best-effort: compute metrics and append them to `trail.db` `metric_snapshots`.

    Metrics are factory-wide (``scope_to_workstream=False``) so milestone trends stay cumulative,
    while ``repo_slug`` / ``workstream`` tag the triggering scope for filtering. Returns the stored
    snapshot, or ``None`` on any failure; it never raises, so it cannot break factory execution.
    Every `trail.db` read and write here shares one ``lock_budget_s`` wall-clock budget, so lock
    contention skips the snapshot instead of stalling the caller; ``None`` (an explicit capture)
    keeps the bounded durable retry semantics instead.
    """
    budget = _facade().best_effort(lock_budget_s) if lock_budget_s is not None else nullcontext()
    try:
        with budget:
            kanban = Path(db_path) if db_path is not None else _facade().default_kanban_db_path()
            metrics = _facade().compute_metrics(
                kanban,
                range_key=range_key,
                workstream=workstream if scope_to_workstream and workstream else None,
                trail_db=trail_db,
            )
            return _facade().record_metric_snapshot(
                metrics,
                source=source,
                range_key=range_key,
                repo_slug=repo_slug,
                workstream=workstream,
                extra=extra,
                db_path=trail_db,
            )
    except Exception as exc:
        _facade().logger.warning("factonio metrics: failed to capture %s snapshot: %s", source, exc)
        return None


def _empty_panel_counts() -> dict[str, int]:
    return {"total": 0, "pass": 0, "reject": 0, "inconclusive": 0, "pending": 0, "disagreements": 0}


_METRIC_PHASES = ("define", "design", "build", "verify-code", "verify-behavior")


def _empty_kanban_metrics(range_key: str, workstream: Optional[str]) -> dict[str, Any]:
    return {
        "range": range_key,
        "workstream": workstream,
        "totals": {"cards": 0, "done": 0, "running": 0, "blocked": 0, "triage": 0, "workstreams": 0},
        "phases": {
            p: {"count": 0, "done": 0, "median_seconds": None, "p90_seconds": None}
            for p in _METRIC_PHASES
        },
        "verification": {
            "code": {"pass": 0, "reject": 0, "inconclusive": 0, "pass_rate": None},
            "behavior": {"pass": 0, "reject": 0, "inconclusive": 0, "pass_rate": None},
        },
        "rework": _rework_block([], []),
        "escapes": {"count": 0, "verified_total": 0, "escape_rate": None},
        "verification_panels": _empty_panel_counts(),
    }


def _metric_rows(conn: sqlite3.Connection, where: list[str], params: list[Any]) -> list[dict[str, Any]]:
    """Chronological, and in board order within one second: a Retry charge depends on it."""
    return [dict(r) for r in conn.execute(
        f"""
        SELECT id, title, status, {WORKSTREAM_SELECT}, skills, created_at, completed_at, consecutive_failures, result, body
          FROM tasks
         WHERE {' AND '.join(where)}
         ORDER BY created_at ASC, rowid ASC
        """,
        params,
    )]


def metric_tasks(
    conn: sqlite3.Connection, *, assignee: str, workstream: Optional[str], cutoff: Optional[float],
    history: Optional[list[dict[str, Any]]] = None,
) -> list[dict[str, Any]]:
    """The Cards the metrics count. ``history`` receives the same read with its specialist Cards: evidence for
    `build_charges`, never counted."""
    where = ["assignee = ?"]
    params: list[Any] = [assignee]
    if workstream:
        where.append(f"{KANBAN_WORKSTREAM_COLUMN} = ?")
        params.append(workstream)
    if cutoff is not None:
        where.append("created_at >= ?")
        params.append(cutoff)

    rows = _metric_rows(conn, where, params)
    if history is not None:
        history += rows
    # Existing metrics ignore specialist Cards: drop them by skill identity before any total, phase or Workstream tally.
    return [t for t in rows if classify_phase(t) != SPECIALIST_PHASE]


def _earlier_cards(conn: sqlite3.Connection, tasks: list[dict[str, Any]], *, assignee: str,
                   cutoff: Optional[float]) -> list[dict[str, Any]]:
    """Every Card created before ``cutoff`` in the Workstreams with a named Build among ``tasks``, in one read: what a
    Build inside the window followed. Evidence for `build_charges`, never counted."""
    keys = sorted({str(t.get("workstream") or "") for t in tasks
                   if classify_phase(t) == "build" and parse_unit_slug(t.get("body")) is not None})
    if cutoff is None or not keys:
        return []
    unassigned = f" OR {KANBAN_WORKSTREAM_COLUMN} IS NULL" if "" in keys else ""
    return _metric_rows(conn, ["assignee = ?", "created_at < ?", f"({KANBAN_WORKSTREAM_COLUMN} IN "
                               f"(SELECT value FROM json_each(?)){unassigned})"], [assignee, cutoff, json.dumps(keys)])


def metric_runs(conn: sqlite3.Connection, task_ids: list[Any]) -> dict[str, list[dict[str, Any]]]:
    """Runs per task with the optional ``error`` cause evidence the Unit Retry budget reads and the optional run
    ``profile``."""
    runs_by_task: dict[str, list[dict[str, Any]]] = {}
    columns = table_columns(conn, "task_runs")
    optional = "".join(f", {name}" for name in ("error", "profile") if name in columns)
    for r in chunked_in_query(
        conn,
        f"SELECT id, task_id, started_at, ended_at, outcome, metadata{optional} FROM task_runs"
        " WHERE task_id IN ({placeholders}) ORDER BY id ASC",
        task_ids,
    ):
        runs_by_task.setdefault(r["task_id"], []).append(dict(r))
    return runs_by_task


def phase_active_seconds(t: dict[str, Any], runs: list[dict[str, Any]]) -> float:
    """Active duration from runs (fallback to completed_at - created_at)."""
    active_s = 0.0
    for r in runs:
        if r.get("started_at") and r.get("ended_at") and r["ended_at"] >= r["started_at"]:
            active_s += float(r["ended_at"]) - float(r["started_at"])
    if active_s <= 0 and t.get("completed_at") and t.get("created_at"):
        active_s = max(0.0, float(t["completed_at"]) - float(t["created_at"]))
    return active_s


def _record_phase(
    phase_counts: dict[str, dict[str, int]],
    phase_durations: dict[str, list[float]],
    phase: str,
    status: str,
    t: dict[str, Any],
    runs: list[dict[str, Any]],
) -> None:
    phase_counts[phase]["count"] += 1
    if status == "done":
        phase_counts[phase]["done"] += 1
    active_s = phase_active_seconds(t, runs)
    if status == "done" and active_s > 0:
        phase_durations[phase].append(active_s)


def verdict_key(verdict: Optional[str]) -> Optional[str]:
    if verdict == "pass":
        return "pass"
    if verdict in REJECT_VERDICTS:
        return "reject"
    if verdict in INCONCLUSIVE_VERDICTS:
        return "inconclusive"
    return None


def _tally_verify_card(
    t: dict[str, Any],
    phase: str,
    status: str,
    runs: list[dict[str, Any]],
    panel_lanes: dict[str, list[dict[str, Any]]],
    verdicts: dict[str, dict[str, int]],
) -> None:
    tag = parse_panel_tag(t.get("body"))
    if tag is not None:
        panel_lanes.setdefault(tag["panel_id"], []).append(panel_lane(t, runs, tag))
    key = verdict_key(card_verdict(phase, status, runs))
    if key is not None:
        verdicts["code" if phase == "verify-code" else "behavior"][key] += 1


def _fill_phases(
    phases: dict[str, Any], phase_durations: dict[str, list[float]], phase_counts: dict[str, dict[str, int]]
) -> None:
    for p, durs in phase_durations.items():
        phases[p] = {
            "count": phase_counts[p]["count"],
            "done": phase_counts[p]["done"],
            "median_seconds": round(statistics.median(durs), 1) if durs else None,
            "p90_seconds": percentile(durs, 90),
        }


def _verification_block(verdicts: dict[str, dict[str, int]]) -> dict[str, Any]:
    # `inconclusive` counts toward the denominator: it is neither a pass nor hidden.
    out: dict[str, Any] = {}
    for name in ("code", "behavior"):
        c = verdicts[name]
        total = c["pass"] + c["reject"] + c["inconclusive"]
        out[name] = {
            "pass": c["pass"],
            "reject": c["reject"],
            "inconclusive": c["inconclusive"],
            "pass_rate": round(c["pass"] / total, 3) if total else None,
        }
    return out


def _ratio(numerator: int, denominator: int, digits: int) -> Optional[float]:
    return round(numerator / denominator, digits) if denominator else None


def _rework_block(impl_run_counts: list[int], unit_executions: list[int]) -> dict[str, Any]:
    """Legacy per-card rework keys plus unified `Retry` keys over executed Build Units.

    ``cards_with_rework`` / ``first_pass_rate`` count Units (a stamped ``(workstream, unit)`` group, else one card), so
    they equal the legacy per-card counts when no Unit stamps exist.
    """
    retries = [max(0, n - 1) for n in unit_executions]
    units_total = len(retries)
    with_retries = sum(1 for n in retries if n > 0)
    return {
        "avg_runs_per_build_card": _ratio(sum(impl_run_counts), len(impl_run_counts), 2),
        "cards_with_rework": with_retries,
        "first_pass_rate": _ratio(units_total - with_retries, units_total, 3),
        "units_total": units_total,
        "units_with_retries": with_retries,
        "total_retries": sum(retries),
        "avg_retries_per_unit": _ratio(sum(retries), units_total, 2),
        "avg_executions_per_unit": _ratio(sum(unit_executions), units_total, 2),
    }


def build_charges(history: Sequence[Mapping[str, Any]], runs_by_task: Mapping[str, list[dict[str, Any]]],
                  records: RetryRecords = NO_RECORDS) -> dict[str, int]:
    """The Retries each counted Build of ``history`` (complete, chronological, specialists included) cost by itself, by
    Card id: `retry_charges.fold_retries` decides, per Workstream as in its status. A merge-only Build and one cancelled
    before it ran are absent. What specialist reruns spend is no Build's charge."""
    boards: dict[str, list[Mapping[str, Any]]] = {}
    for card in history:
        boards.setdefault(str(card.get("workstream") or ""), []).append(card)
    charges: dict[str, int] = {}
    for cards in boards.values():
        runs = {c["id"]: runs_by_task[c["id"]] for c in cards if c["id"] in runs_by_task}
        fold = fold_retries(cards, runs, records._replace(reruns=()), implicit_unit=True)
        charges.update((cid, charge.retries) for cid, charge in fold.builds.items())
    return charges


def executed_units(builds: Sequence[dict[str, Any]], runs_by_task: Mapping[str, list[dict[str, Any]]],
                   charges: Optional[Mapping[str, int]] = None) -> list[tuple[list[dict[str, Any]], int]]:
    """``(its counted Builds, budgeted executions)`` per Unit among ``builds``: a stamped ``(workstream, unit)`` group
    that ran or holds repeat Cards costs one execution plus its Builds' ``charges`` (`build_charges`), an unstamped Card
    that ran its budgeted runs; unstarted singletons never count. Without ``charges``, ``builds`` alone decide them, which
    shows no pass."""
    charges = build_charges(builds, runs_by_task) if charges is None else charges
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for task in builds:
        if str(task["id"]) in charges:
            slug = parse_unit_slug(task.get("body"))
            key: tuple[str, ...] = (str(task["id"]),) if slug is None else (str(task.get("workstream") or ""), slug)
            groups.setdefault(key, []).append(task)
    units = []
    for key, group in groups.items():
        ran = any(runs_by_task.get(t["id"]) for t in group)
        if len(key) > 1 and (ran or len(group) > 1):
            units.append((group, 1 + sum(charges[str(t["id"])] for t in group)))
        elif ran:
            units.append((group, task_budgeted_runs(runs_by_task, group[0]["id"])))
    return units


def unit_executions(builds: Sequence[dict[str, Any]], runs_by_task: Mapping[str, list[dict[str, Any]]],
                    charges: Optional[Mapping[str, int]] = None) -> list[int]:
    """The budgeted executions of each of the `executed_units`."""
    return [executions for _, executions in executed_units(builds, runs_by_task, charges)]


def _panel_block(panel_lanes: dict[str, list[dict[str, Any]]], rosters: Mapping[str, PanelRoster]) -> dict[str, int]:
    """Panels by consensus, each judged against its recorded roster, so a panel that lost a lane never counts as passed."""
    panel_counts = _empty_panel_counts()
    for panel_id, lanes in panel_lanes.items():
        agg = summarize_panel(panel_id, lanes, roster=rosters.get(panel_id))
        panel_counts["total"] += 1
        panel_counts[agg["consensus"]] += 1
        if agg["has_disagreement"]:
            panel_counts["disagreements"] += 1
    return panel_counts


def _tally_metric_tasks(
    tasks: list[dict[str, Any]], runs_by_task: dict[str, list[dict[str, Any]]], totals: dict[str, Any],
) -> dict[str, Any]:
    """One pass over the windowed cards: status totals (into ``totals``), phases, verdicts, Builds and escapes."""
    phase_durations: dict[str, list[float]] = {p: [] for p in _METRIC_PHASES}
    phase_counts = {p: {"count": 0, "done": 0} for p in phase_durations}
    verdicts = {k: {"pass": 0, "reject": 0, "inconclusive": 0} for k in ("code", "behavior")}
    impl_run_counts: list[int] = []
    impl_tasks: list[dict[str, Any]] = []
    escape_count = 0
    panel_lanes: dict[str, list[dict[str, Any]]] = {}

    for t in tasks:
        status = str(t.get("status") or "")
        totals["cards"] += 1
        if status in ("done", "running", "blocked", "triage"):
            totals[status] += 1

        if str(t.get("title") or "").lower().startswith("[escape]"):
            escape_count += 1

        phase = classify_phase(t)
        runs = runs_by_task.get(t["id"], [])

        if phase in phase_counts:
            _record_phase(phase_counts, phase_durations, phase, status, t, runs)

        if phase == "build":
            impl_tasks.append(t)
            if runs:
                impl_run_counts.append(len(runs))

        if phase in VERIFY_PHASES:
            _tally_verify_card(t, phase, status, runs, panel_lanes, verdicts)
    return {
        "phase_durations": phase_durations,
        "phase_counts": phase_counts,
        "verdicts": verdicts,
        "impl_run_counts": impl_run_counts,
        "builds": impl_tasks,
        "escape_count": escape_count,
        "panel_lanes": panel_lanes,
    }


def _compute_kanban_metrics(
    db_path: Path,
    *,
    range_key: str,
    workstream: Optional[str],
    assignee: str,
    now: Optional[float],
    trail_db: Optional[Path] = None,
) -> dict[str, Any]:
    if range_key not in RANGE_SECONDS:
        raise ValueError(f"Unsupported range {range_key!r} (expected one of {', '.join(RANGE_SECONDS)})")

    now_ts = float(now if now is not None else time.time())
    window = RANGE_SECONDS[range_key]
    cutoff = (now_ts - window) if window is not None else None

    empty = _empty_kanban_metrics(range_key, workstream)

    conn = _facade()._open_ro(db_path)
    if conn is None:
        return empty

    try:
        with closing(conn), read_snapshot(conn):
            history: list[dict[str, Any]] = []
            tasks = metric_tasks(conn, assignee=assignee, workstream=workstream, cutoff=cutoff, history=history)
            if not tasks:
                return empty

            history = _earlier_cards(conn, tasks, assignee=assignee, cutoff=cutoff) + history
            runs_by_task = metric_runs(conn, [t["id"] for t in history])

            acc = _tally_metric_tasks(tasks, runs_by_task, empty["totals"])
            phase_durations, phase_counts, verdicts = acc["phase_durations"], acc["phase_counts"], acc["verdicts"]
            impl_run_counts, escape_count = acc["impl_run_counts"], acc["escape_count"]

            empty["totals"]["workstreams"] = len({str(t["workstream"]) for t in tasks if t.get("workstream")})
            _fill_phases(empty["phases"], phase_durations, phase_counts)
            empty["verification"] = _verification_block(verdicts)

            charges = build_charges(history, runs_by_task, read_retry_records(db_path=trail_db))
            empty["rework"] = _rework_block(impl_run_counts, unit_executions(acc["builds"], runs_by_task, charges))

            verified_total = max(verdicts["code"]["pass"], verdicts["behavior"]["pass"])
            empty["escapes"] = {
                "count": escape_count,
                "verified_total": verified_total,
                "escape_rate": round(escape_count / verified_total, 3) if verified_total else None,
            }
            empty["verification_panels"] = _panel_block(acc["panel_lanes"], _panel_rosters(_spawn_verify_rows(
                workstream=workstream, since=_since_iso(cutoff), trail_db=trail_db, include_superseded=None))
                if acc["panel_lanes"] else {})
            return empty
    except sqlite3.Error:
        return empty
