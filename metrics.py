"""Read-only SQLite metrics and Thread Cards queries over Hermes kanban.db."""

from __future__ import annotations

import logging
import sqlite3
import statistics
import time
from contextlib import closing, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from .arena import list_arena_summaries
from .config import (
    PLUGIN_ID,
    WORKER_PROFILE,
    get_root_hermes_home_path,
    list_repos,
    resolve_default_max_fix_rounds,
)
from .store_kanban import chunked_in_query, open_kanban_ro, resolve_kanban_db_path, table_columns
from .trail import (
    BEST_EFFORT_BUDGET_S,
    best_effort,
    contains_holdout_reference,
    merged_prs_from_trail,
    query_decisions,
    record_metric_snapshot,
    summarize_metric_snapshots,
    summarize_trail,
    workstream_modes_from_trail,
    workstream_repos_from_trail,
)
from .validators import OWNER_REPO_RE, SLUG_RE, is_full_sha, safe_tenant_dirname
from .verification import (  # public re-exports: verification projections moved out of metrics
    BLACKBOX_MODE_LAYER_A_DETERMINISTIC,
    aggregate_panel_verdicts as aggregate_panel_verdicts,
    card_targets as card_targets,
    card_verdict as card_verdict,
    classify_phase as classify_phase,
    expected_panel_lane_ids as expected_panel_lane_ids,
    extract_local_target as extract_local_target,
    load_panel_lanes as load_panel_lanes,
    local_branch_verification_status as local_branch_verification_status,
    local_target_from_metadata as local_target_from_metadata,
    panel_lane,
    parse_arena_tag as parse_arena_tag,
    parse_panel_tag as parse_panel_tag,
    parse_workstream_mode as parse_workstream_mode,
    load_runs_by_task,
    summarize_panel as summarize_panel,
    text_or_none,
    valid_layer_a_receipt,
)
from .vocabulary import INCONCLUSIVE_VERDICTS, REJECT_VERDICTS, VERIFY_PHASES

logger = logging.getLogger("factonio.metrics")

RANGE_SECONDS: dict[str, Optional[int]] = {
    "7d": 7 * 86400,
    "30d": 30 * 86400,
    "90d": 90 * 86400,
    "all": None,
}


# Legacy private names (imported by older callers and tests).
_card_targets = card_targets
_card_verdict = card_verdict
_extract_local_target = extract_local_target
_local_target_from_metadata = local_target_from_metadata
_panel_lane = panel_lane
_text_or_none = text_or_none
_open_ro = open_kanban_ro
_table_columns = table_columns
_REJECT_VERDICTS = REJECT_VERDICTS
_INCONCLUSIVE_VERDICTS = INCONCLUSIVE_VERDICTS
_VERIFY_PHASES = VERIFY_PHASES

_COUNT_KEYS = ("running", "blocked", "triage", "ready", "done", "todo", "review")
# Run outcomes that are not failures: a clean latest run clears any stale error.
_CLEAN_OUTCOMES = frozenset({"completed", "review_requested", "changes_requested", "scheduled", "approved"})


def _empty_counts() -> dict[str, int]:
    counts = {k: 0 for k in _COUNT_KEYS}
    counts.update({"rejected": 0, "inconclusive": 0, "attention": 0, "total": 0})
    return counts


def _active_duration_seconds(runs: list[dict[str, Any]], now_ts: float) -> Optional[int]:
    """Sum of run durations, including live elapsed time for an in-flight run."""
    total = 0.0
    seen = False
    for run in runs:
        started = run.get("started_at")
        if started is None:
            continue
        try:
            start_f = float(started)
            ended = run.get("ended_at")
            end_f = float(ended) if ended is not None else now_ts
        except (TypeError, ValueError):
            continue
        seen = True
        total += max(0.0, end_f - start_f)
    return int(total) if seen else None


def _card_summary(task: dict[str, Any], status: str, runs: list[dict[str, Any]]) -> Optional[str]:
    for run in reversed(runs):
        text = _text_or_none(run.get("summary"))
        if text:
            return text
    if status not in ("blocked", "triage"):
        return _text_or_none(task.get("result"))
    return None


def _card_last_error(task: dict[str, Any], status: str, runs: list[dict[str, Any]]) -> Optional[str]:
    if runs:
        last = runs[-1]
        if last.get("outcome") in _CLEAN_OUTCOMES:
            return None
        err = _text_or_none(last.get("error"))
        if err:
            return err
    if status != "done":
        return _text_or_none(task.get("last_failure_error"))
    return None


def _report_exists(path: str) -> bool:
    try:
        p = Path(path)
        return p.is_file() and p.stat().st_size > 0
    except (OSError, ValueError):
        return False


def _positive_int(value: Any) -> Optional[int]:
    return value if type(value) is int and value >= 1 else None


def _card_repo(card: Mapping[str, Any]) -> Optional[str]:
    for target in (card.get("pr"), card.get("local_target")):
        repo = target.get("repo") if isinstance(target, Mapping) else None
        if isinstance(repo, str) and repo.strip():
            return repo.strip()
    return None


def _registered_repo(needle: Optional[str], repos: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """The registry entry whose slug or ``owner/repo`` equals ``needle`` (case-insensitive)."""
    key = (needle or "").strip().lower()
    if not key:
        return None
    for slug, info in repos.items():
        if isinstance(info, Mapping) and key in (str(slug).lower(), str(info.get("repo") or "").lower()):
            return info
    return None


def _tenant_prefix_repo(tenant: str, repos: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """Longest registered ``slug-`` / ``owner-name-`` prefix of ``tenant`` (`make_tenant` naming)."""
    best: tuple[int, Optional[Mapping[str, Any]]] = (0, None)
    for slug, info in repos.items():
        if not isinstance(info, Mapping):
            continue
        for base in {SLUG_RE.sub("-", str(name).lower()).strip("-") for name in (slug, info.get("repo") or "")}:
            if base and (tenant == base or tenant.startswith(base + "-")) and len(base) > best[0]:
                best = (len(base), info)
    return best[1]


def _resolve_repo_max_fix_rounds(
    tenant: str,
    cards_for_tenant: Sequence[Mapping[str, Any]],
    trail_repo: Optional[str],
    repos: Mapping[str, Any],
    default_max: Any,
) -> Optional[int]:
    """Fix-round budget of the tenant's registered repo (newest card target, trail slug, tenant prefix).

    ``None`` when no registered repo resolves or the configured budget is not a positive ``int``
    (``default_max`` is already ``None`` when config.yaml is corrupt or unreadable).
    """
    card_repo = next((r for r in map(_card_repo, cards_for_tenant) if r), None)
    info = (
        _registered_repo(card_repo, repos)
        or _registered_repo(trail_repo, repos)
        or _tenant_prefix_repo(tenant.lower(), repos)
    )
    if info is None:
        return None
    # A present key is authoritative (explicit null fails closed); only an omitted key inherits the default.
    return _positive_int(info["max_fix_rounds"] if "max_fix_rounds" in info else default_max)


def _collect_card_prs_by_tenant(cards: Iterable[Mapping[str, Any]]) -> dict[str, set[tuple[str, int]]]:
    """``{tenant: {(owner/repo lowercase, pr_number)}}`` for the PRs present on each tenant's cards."""
    out: dict[str, set[tuple[str, int]]] = {}
    for card in cards:
        pr, tenant = card.get("pr"), card.get("tenant")
        if not isinstance(pr, Mapping) or not isinstance(tenant, str) or not tenant:
            continue
        repo, number = pr.get("repo"), _positive_int(pr.get("number"))
        if isinstance(repo, str) and repo.strip() and number is not None:
            out.setdefault(tenant, set()).add((repo.strip().lower(), number))
    return out


def _repo_aliases(repos: Mapping[str, Any]) -> dict[str, str]:
    """Lowercase slug and ``owner/repo`` keys onto each registered repo's canonical ``owner/repo``."""
    aliases: dict[str, str] = {}
    for slug, info in repos.items():
        full = info.get("repo") if isinstance(info, Mapping) else None
        if isinstance(full, str) and OWNER_REPO_RE.match(full) and not contains_holdout_reference(full):
            aliases[str(slug).lower()] = full
            aliases[full.lower()] = full
    return aliases


def _registry_snapshot() -> tuple[dict[str, Any], Any]:
    """``(repos, default_max_fix_rounds)`` read-only from the root profile; fail-closed ``({}, None)``."""
    try:
        repos = list_repos()
        default_max = resolve_default_max_fix_rounds()
    except (ImportError, OSError, ValueError, TypeError) as exc:  # the enrichment degrades; /cards never fails
        logger.debug("factonio metrics: repo registry unavailable: %s", exc)
        return {}, None
    return (repos if isinstance(repos, dict) else {}), default_max


def _resolve_workstreams(
    tenants: list[str],
    card_modes: Mapping[str, dict[str, Any]],
    *,
    trail_db: Optional[Path] = None,
    cards: Sequence[Mapping[str, Any]] = (),
) -> dict[str, dict[str, Any]]:
    """``{tenant: {kind, read_only, report_path, report_exists, max_fix_rounds, merged_prs}}``.

    Strictly read-only (never mkdir, never creates `trail.db` / `repos.json` / `config.yaml`).
    """
    trail_modes = workstream_modes_from_trail(tenants, db_path=trail_db)
    runs_root = get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / "runs"
    repos, default_max = _registry_snapshot() if tenants else ({}, None)
    trail_repos = workstream_repos_from_trail(tenants, db_path=trail_db)
    merged = merged_prs_from_trail(
        tenants, card_prs_by_tenant=_collect_card_prs_by_tenant(cards), repo_aliases=_repo_aliases(repos),
        db_path=trail_db,
    )
    out: dict[str, dict[str, Any]] = {}
    for tenant in tenants:
        card = card_modes.get(tenant) or {}
        kind = (trail_modes.get(tenant) or {}).get("kind") or card.get("kind")
        entry: dict[str, Any] = {"kind": kind, "read_only": False, "report_path": None, "report_exists": False}
        if kind == "investigate":
            safe = safe_tenant_dirname(tenant)
            path = card.get("report_path") or str(runs_root / safe / "investigation.md")
            entry["read_only"] = True
            if not contains_holdout_reference(path):
                entry["report_path"] = path
                entry["report_exists"] = _report_exists(path)
        tenant_cards = [c for c in cards if c.get("tenant") == tenant]
        entry["max_fix_rounds"] = _resolve_repo_max_fix_rounds(
            tenant, tenant_cards, trail_repos.get(tenant), repos, default_max
        )
        entry["merged_prs"] = merged.get(tenant, [])
        out[tenant] = entry
    return out


def _percentile(values: list[float], pct: float) -> Optional[float]:
    if not values:
        return None
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((pct / 100.0) * (len(s) - 1)))))
    return round(s[idx], 1)


def _since_iso(cutoff: Optional[float]) -> Optional[str]:
    return datetime.fromtimestamp(cutoff, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ") if cutoff is not None else None


def _trail_metrics(
    *, tenant: Optional[str], cutoff: Optional[float], trail_db: Optional[Path] = None
) -> dict[str, Any]:
    """Additive `trail` block summarizing `trail.db` decisions for the same tenant/range window."""
    since = _since_iso(cutoff)
    try:
        summary = summarize_trail(tenant=tenant, since=since, db_path=trail_db)
    except (sqlite3.Error, OSError):
        # An unreadable trail.db must not take down the Kanban KPIs it is appended to.
        summary = {}
    return {
        "decision_count": int(summary.get("total") or 0),
        "active_count": int(summary.get("active") or 0),
        "superseded_count": int(summary.get("superseded") or 0),
        "by_tenant": dict(summary.get("by_tenant") or {}),
        "by_phase": dict(summary.get("by_phase") or {}),
    }


def _history_metrics(*, tenant: Optional[str], trail_db: Optional[Path] = None) -> dict[str, Any]:
    """Additive `history` block: how many long-term `metric_snapshots` exist (all time) for ``tenant``."""
    try:
        summary = summarize_metric_snapshots(tenant=tenant, db_path=trail_db)
    except (sqlite3.Error, OSError, ValueError):
        # A missing or unreadable trail.db must not take down the Kanban KPIs.
        summary = {}
    return {"snapshot_count": int(summary.get("total") or 0), "latest_ts": summary.get("latest_ts")}


def _layer_a_rows(*, tenant: Optional[str], since: Optional[str], trail_db: Optional[Path]) -> list[dict[str, Any]]:
    """Active `spawn_verify` rows that replaced the Black-Box card with a deterministic Layer A (read-only);
    each is its evidence plus the row's ``tenant`` under ``_row_tenant``."""
    try:
        rows = query_decisions(tenant=tenant, phase="verify", since=since, limit=500, db_path=trail_db,
                               include_superseded=False)
    except (sqlite3.Error, OSError, ValueError):
        return []
    out: list[dict[str, Any]] = []
    for r in rows:
        ev = r.get("evidence") or {}
        if (r.get("decision") == "spawn_verify" and ev.get("blackbox_mode") == BLACKBOX_MODE_LAYER_A_DETERMINISTIC
                and ev.get("verify_blackbox_task_id") is None):
            out.append({**ev, "_row_tenant": r.get("tenant")})
    return out


def _layer_a_diff_cards(db_path: Path, rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The ``verify_diff_task_id`` cards the rows name, by id (read-only; unreadable -> none, so fail closed)."""
    ids = sorted({ev["verify_diff_task_id"] for ev in rows if isinstance(ev.get("verify_diff_task_id"), str)
                  and ev["verify_diff_task_id"]})
    conn = _open_ro(db_path) if ids else None
    if conn is None:
        return {}
    try:
        with closing(conn):
            found = chunked_in_query(conn, "SELECT id, title, assignee, tenant, skills, body, result FROM tasks "
                                           "WHERE id IN ({placeholders})", ids)
    except sqlite3.Error:
        return {}
    return {str(r["id"]): dict(r) for r in found}


def _layer_a_target_mode(ev: Mapping[str, Any]) -> Optional[str]:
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


def _card_expected_head(card: Mapping[str, Any]) -> Optional[str]:
    """The one full SHA (lowercased) the Diff card's ``- Expected HEAD SHA:`` stamp binds; missing, malformed or
    conflicting stamps -> None."""
    stamps = {line[len(_EXPECTED_HEAD_PREFIX):] for line in str(card.get("body") or "").splitlines()
              if line.startswith(_EXPECTED_HEAD_PREFIX)}
    value = stamps.pop() if len(stamps) == 1 else ""
    return value[:-1].lower() if value.endswith("`") and is_full_sha(value[:-1]) else None


def _pr_target_matches(ev: Mapping[str, Any], pr: Optional[dict[str, Any]], card: Mapping[str, Any]) -> bool:
    num, sha, expected = ev.get("pr_number"), ev.get("head_sha"), _card_expected_head(card)
    if pr is None or isinstance(num, bool) or not isinstance(num, int):
        return False
    if expected is None or not is_full_sha(sha) or str(sha).lower() != expected:
        return False
    return num == pr["number"] and _same_repo(ev, pr.get("repo"))


def _layer_a_row_verified(ev: Mapping[str, Any], diff_cards: Mapping[str, dict[str, Any]]) -> bool:
    """A Layer A row counts as a pass only with a valid receipt, no Black-Box card, and a target that matches the
    named ``verify-diff`` card (same tenant) exactly, PR targets including the card's expected full HEAD SHA;
    anything else fails closed."""
    if not valid_layer_a_receipt(ev.get("layer_a_receipt")) or ev.get("blackbox_card_id") is not None:
        return False
    card = diff_cards.get(str(ev.get("verify_diff_task_id")))
    if card is None or classify_phase(card) != "verify-diff":
        return False
    if ev.get("_row_tenant") and card.get("tenant") != ev.get("_row_tenant"):
        return False
    pr, local = card_targets(card, [])
    mode = _layer_a_target_mode(ev)
    return (mode == "local" and _local_target_matches(ev, local)) or (mode == "pr" and _pr_target_matches(ev, pr, card))


def _in_assignee_scope(ev: Mapping[str, Any], diff_cards: Mapping[str, dict[str, Any]], assignee: str) -> bool:
    """A Layer A row belongs to ``assignee`` unless its named Diff card exists under another assignee; a missing
    card stays in scope so a tampered receipt still counts as ``inconclusive`` (fail closed)."""
    card = diff_cards.get(str(ev.get("verify_diff_task_id")))
    return card is None or card.get("assignee") == assignee


def _apply_layer_a_metrics(result: dict[str, Any], rows: list[dict[str, Any]],
                           diff_cards: Mapping[str, dict[str, Any]]) -> None:
    """Count each deterministic Layer A as a Black-Box pass only when `_layer_a_row_verified`, else `inconclusive`;
    additive ``deterministic_layer_a`` (the verified count) appears only when such rows exist."""
    if not rows:
        return
    bb = result["verification"]["blackbox"]
    passed = sum(1 for ev in rows if _layer_a_row_verified(ev, diff_cards))
    bb["deterministic_layer_a"] = passed
    bb["pass"] += passed
    bb["inconclusive"] += len(rows) - passed
    total = bb["pass"] + bb["reject"] + bb["inconclusive"]
    bb["pass_rate"] = round(bb["pass"] / total, 3) if total else None
    esc = result["escapes"]
    esc["verified_total"] = max(result["verification"]["diff"]["pass"], bb["pass"])
    esc["escape_rate"] = round(esc["count"] / esc["verified_total"], 3) if esc["verified_total"] else None


def compute_metrics(
    db_path: Path,
    *,
    range_key: str = "30d",
    tenant: Optional[str] = None,
    assignee: str = WORKER_PROFILE,
    now: Optional[float] = None,
    trail_db: Optional[Path] = None,
) -> dict[str, Any]:
    """Compute phase durations, verification pass rates, rework, escape rate, trail and history counts."""
    result = _compute_kanban_metrics(db_path, range_key=range_key, tenant=tenant, assignee=assignee, now=now)
    window = RANGE_SECONDS[range_key]
    now_ts = float(now if now is not None else time.time())
    cutoff = (now_ts - window) if window is not None else None
    result["trail"] = _trail_metrics(tenant=tenant, cutoff=cutoff, trail_db=trail_db)
    rows = _layer_a_rows(tenant=tenant, since=_since_iso(cutoff), trail_db=trail_db)
    diff_cards = _layer_a_diff_cards(db_path, rows)
    rows = [ev for ev in rows if _in_assignee_scope(ev, diff_cards, assignee)]
    _apply_layer_a_metrics(result, rows, diff_cards)
    result["history"] = _history_metrics(tenant=tenant, trail_db=trail_db)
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
    tenant: Optional[str] = None,
    scope_to_tenant: bool = False,
    extra: Optional[Mapping[str, Any]] = None,
    trail_db: Optional[Path] = None,
    lock_budget_s: Optional[float] = BEST_EFFORT_BUDGET_S,
) -> Optional[dict[str, Any]]:
    """Best-effort: compute metrics and append them to `trail.db` `metric_snapshots`.

    Metrics are factory-wide (``scope_to_tenant=False``) so milestone trends stay cumulative,
    while ``repo_slug`` / ``tenant`` tag the triggering scope for filtering. Returns the stored
    snapshot, or ``None`` on any failure; it never raises, so it cannot break factory execution.
    Every `trail.db` read and write here shares one ``lock_budget_s`` wall-clock budget, so lock
    contention skips the snapshot instead of stalling the caller; ``None`` (an explicit capture)
    keeps the bounded durable retry semantics instead.
    """
    budget = best_effort(lock_budget_s) if lock_budget_s is not None else nullcontext()
    try:
        with budget:
            kanban = Path(db_path) if db_path is not None else default_kanban_db_path()
            metrics = compute_metrics(
                kanban,
                range_key=range_key,
                tenant=tenant if scope_to_tenant and tenant else None,
                trail_db=trail_db,
            )
            return record_metric_snapshot(
                metrics,
                source=source,
                range_key=range_key,
                repo_slug=repo_slug,
                tenant=tenant,
                extra=extra,
                db_path=trail_db,
            )
    except Exception as exc:
        logger.warning("factonio metrics: failed to capture %s snapshot: %s", source, exc)
        return None


def _empty_panel_counts() -> dict[str, int]:
    return {"total": 0, "pass": 0, "reject": 0, "inconclusive": 0, "pending": 0, "disagreements": 0}


_METRIC_PHASES = ("define", "design", "implement", "verify-diff", "verify-blackbox")


def _empty_kanban_metrics(range_key: str, tenant: Optional[str]) -> dict[str, Any]:
    return {
        "range": range_key,
        "tenant": tenant,
        "totals": {"cards": 0, "done": 0, "running": 0, "blocked": 0, "triage": 0, "workstreams": 0},
        "phases": {
            p: {"count": 0, "done": 0, "median_seconds": None, "p90_seconds": None}
            for p in _METRIC_PHASES
        },
        "verification": {
            "diff": {"pass": 0, "reject": 0, "inconclusive": 0, "pass_rate": None},
            "blackbox": {"pass": 0, "reject": 0, "inconclusive": 0, "pass_rate": None},
        },
        "rework": {"avg_runs_per_implement_card": None, "cards_with_rework": 0, "first_pass_rate": None},
        "escapes": {"count": 0, "verified_total": 0, "escape_rate": None},
        "verification_panels": _empty_panel_counts(),
    }


def _metric_tasks(
    conn: sqlite3.Connection, *, assignee: str, tenant: Optional[str], cutoff: Optional[float]
) -> list[dict[str, Any]]:
    where = ["assignee = ?"]
    params: list[Any] = [assignee]
    if tenant:
        where.append("tenant = ?")
        params.append(tenant)
    if cutoff is not None:
        where.append("created_at >= ?")
        params.append(cutoff)

    return [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT id, title, status, tenant, skills, created_at, completed_at, consecutive_failures, result, body
              FROM tasks
             WHERE {' AND '.join(where)}
             ORDER BY created_at ASC
            """,
            params,
        ).fetchall()
    ]


def _metric_runs(conn: sqlite3.Connection, task_ids: list[Any]) -> dict[str, list[dict[str, Any]]]:
    runs_by_task: dict[str, list[dict[str, Any]]] = {}
    for r in chunked_in_query(
        conn,
        "SELECT id, task_id, started_at, ended_at, outcome, metadata FROM task_runs"
        " WHERE task_id IN ({placeholders}) ORDER BY id ASC",
        task_ids,
    ):
        runs_by_task.setdefault(r["task_id"], []).append(dict(r))
    return runs_by_task


def _phase_active_seconds(t: dict[str, Any], runs: list[dict[str, Any]]) -> float:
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
    active_s = _phase_active_seconds(t, runs)
    if status == "done" and active_s > 0:
        phase_durations[phase].append(active_s)


def _verdict_key(verdict: Optional[str]) -> Optional[str]:
    if verdict == "pass":
        return "pass"
    if verdict in _REJECT_VERDICTS:
        return "reject"
    if verdict in _INCONCLUSIVE_VERDICTS:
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
        panel_lanes.setdefault(tag["panel_id"], []).append(_panel_lane(t, runs, tag))
    key = _verdict_key(_card_verdict(phase, status, runs))
    if key is not None:
        verdicts["diff" if phase == "verify-diff" else "blackbox"][key] += 1


def _fill_phases(
    phases: dict[str, Any], phase_durations: dict[str, list[float]], phase_counts: dict[str, dict[str, int]]
) -> None:
    for p, durs in phase_durations.items():
        phases[p] = {
            "count": phase_counts[p]["count"],
            "done": phase_counts[p]["done"],
            "median_seconds": round(statistics.median(durs), 1) if durs else None,
            "p90_seconds": _percentile(durs, 90),
        }


def _verification_block(verdicts: dict[str, dict[str, int]]) -> dict[str, Any]:
    # `inconclusive` counts toward the denominator: it is neither a pass nor hidden.
    out: dict[str, Any] = {}
    for name in ("diff", "blackbox"):
        c = verdicts[name]
        total = c["pass"] + c["reject"] + c["inconclusive"]
        out[name] = {
            "pass": c["pass"],
            "reject": c["reject"],
            "inconclusive": c["inconclusive"],
            "pass_rate": round(c["pass"] / total, 3) if total else None,
        }
    return out


def _rework_block(impl_run_counts: list[int]) -> dict[str, Any]:
    impl_rework_cards = sum(1 for n in impl_run_counts if n > 1)
    return {
        "avg_runs_per_implement_card": round(sum(impl_run_counts) / len(impl_run_counts), 2),
        "cards_with_rework": impl_rework_cards,
        "first_pass_rate": round((len(impl_run_counts) - impl_rework_cards) / len(impl_run_counts), 3),
    }


def _panel_block(panel_lanes: dict[str, list[dict[str, Any]]]) -> dict[str, int]:
    panel_counts = _empty_panel_counts()
    for lanes in panel_lanes.values():
        agg = aggregate_panel_verdicts(lanes)
        panel_counts["total"] += 1
        panel_counts[agg["consensus"]] += 1
        if agg["has_disagreement"]:
            panel_counts["disagreements"] += 1
    return panel_counts


def _tally_metric_tasks(
    tasks: list[dict[str, Any]], runs_by_task: dict[str, list[dict[str, Any]]], totals: dict[str, Any]
) -> dict[str, Any]:
    """One pass over the windowed cards: status totals (into ``totals``), phases, verdicts, rework and escapes."""
    phase_durations: dict[str, list[float]] = {p: [] for p in _METRIC_PHASES}
    phase_counts = {p: {"count": 0, "done": 0} for p in phase_durations}
    verdicts = {k: {"pass": 0, "reject": 0, "inconclusive": 0} for k in ("diff", "blackbox")}
    impl_run_counts: list[int] = []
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

        if phase == "implement" and runs:
            impl_run_counts.append(len(runs))

        if phase in _VERIFY_PHASES:
            _tally_verify_card(t, phase, status, runs, panel_lanes, verdicts)
    return {
        "phase_durations": phase_durations,
        "phase_counts": phase_counts,
        "verdicts": verdicts,
        "impl_run_counts": impl_run_counts,
        "escape_count": escape_count,
        "panel_lanes": panel_lanes,
    }


def _compute_kanban_metrics(
    db_path: Path,
    *,
    range_key: str,
    tenant: Optional[str],
    assignee: str,
    now: Optional[float],
) -> dict[str, Any]:
    if range_key not in RANGE_SECONDS:
        raise ValueError(f"Unsupported range {range_key!r} (expected one of {', '.join(RANGE_SECONDS)})")

    now_ts = float(now if now is not None else time.time())
    window = RANGE_SECONDS[range_key]
    cutoff = (now_ts - window) if window is not None else None

    empty = _empty_kanban_metrics(range_key, tenant)

    conn = _open_ro(db_path)
    if conn is None:
        return empty

    try:
        with closing(conn):
            tasks = _metric_tasks(conn, assignee=assignee, tenant=tenant, cutoff=cutoff)
            if not tasks:
                return empty

            runs_by_task = _metric_runs(conn, [t["id"] for t in tasks])

            acc = _tally_metric_tasks(tasks, runs_by_task, empty["totals"])
            phase_durations, phase_counts, verdicts = acc["phase_durations"], acc["phase_counts"], acc["verdicts"]
            impl_run_counts, escape_count = acc["impl_run_counts"], acc["escape_count"]

            empty["totals"]["workstreams"] = len({str(t["tenant"]) for t in tasks if t.get("tenant")})
            _fill_phases(empty["phases"], phase_durations, phase_counts)
            empty["verification"] = _verification_block(verdicts)

            if impl_run_counts:
                empty["rework"] = _rework_block(impl_run_counts)

            verified_total = max(verdicts["diff"]["pass"], verdicts["blackbox"]["pass"])
            empty["escapes"] = {
                "count": escape_count,
                "verified_total": verified_total,
                "escape_rate": round(escape_count / verified_total, 3) if verified_total else None,
            }
            empty["verification_panels"] = _panel_block(acc["panel_lanes"])
            return empty
    except sqlite3.Error:
        return empty


def thread_cards(
    db_path: Path,
    *,
    session_id: Optional[str] = None,
    tenant: Optional[str] = None,
    assignee: str = WORKER_PROFILE,
    limit: int = 100,
    trail_db: Optional[Path] = None,
) -> dict[str, Any]:
    """Return Factonio Kanban cards for a chat session (or all active cards if omitted).

    Additive read-only context: ``workstreams`` (mode per in-scope tenant, plus an explicitly queried
    ``tenant``) and ``arenas`` (Dashboard-safe `/arena` summaries for the same tenants, newest first).
    """
    result, card_modes = _thread_card_rows(db_path, session_id=session_id, tenant=tenant, assignee=assignee, limit=limit)
    tenants = sorted({str(c["tenant"]) for c in result["cards"] if c.get("tenant")} | ({tenant} if tenant else set()))
    workstreams = _resolve_workstreams(tenants, card_modes, trail_db=trail_db, cards=result["cards"])
    for card in result["cards"]:
        card["workstream_kind"] = (workstreams.get(str(card.get("tenant") or "")) or {}).get("kind")
    result["workstreams"] = workstreams
    result["arenas"] = _arena_summaries(tenants, db_path)
    return result


def _arena_summaries(tenants: list[str], db_path: Path) -> list[dict[str, Any]]:
    if not tenants:
        return []
    try:
        return list_arena_summaries(tenants=tenants, db_path=db_path)
    except (sqlite3.Error, OSError, ValueError):
        return []


def _session_scope(
    conn: sqlite3.Connection, session_id: str, where: list[str], params: list[Any]
) -> None:
    # Include cards directly stamped with session_id, subscribed via kanban_notify_subs,
    # and sibling cards sharing their tenant.
    matched_ids: set[str] = set()
    seed_tenants_set: set[str] = set()
    for r in conn.execute(
        "SELECT id, tenant FROM tasks WHERE session_id = ?",
        (session_id,),
    ).fetchall():
        matched_ids.add(r["id"])
        if r["tenant"]:
            seed_tenants_set.add(r["tenant"])
    try:
        for r in conn.execute(
            """
            SELECT t.id, t.tenant
              FROM kanban_notify_subs s
              JOIN tasks t ON t.id = s.task_id
             WHERE s.chat_id = ?
            """,
            (session_id,),
        ).fetchall():
            matched_ids.add(r["id"])
            if r["tenant"]:
                seed_tenants_set.add(r["tenant"])
    except sqlite3.Error:
        pass
    clauses = ["session_id = ?"]
    params.append(session_id)
    if matched_ids:
        ph_ids = ",".join("?" for _ in matched_ids)
        clauses.append(f"id IN ({ph_ids})")
        params.extend(sorted(matched_ids))
    if seed_tenants_set:
        ph_t = ",".join("?" for _ in seed_tenants_set)
        clauses.append(f"tenant IN ({ph_t})")
        params.extend(sorted(seed_tenants_set))
    where.append("(" + " OR ".join(clauses) + ")")


def _card_parents(conn: sqlite3.Connection, task_ids: list[Any]) -> dict[str, list[str]]:
    parents_by_child: dict[str, list[str]] = {}
    for link_table in ("task_links", "task_deps"):
        try:
            for edge in chunked_in_query(
                conn,
                f"SELECT parent_id, child_id FROM {link_table} WHERE child_id IN ({{placeholders}})",
                task_ids,
            ):
                parents_by_child.setdefault(edge["child_id"], []).append(edge["parent_id"])
            break
        except sqlite3.Error:
            continue
    return parents_by_child


def _stamp_card_modes(
    rows: list[dict[str, Any]], runs_by_task: dict[str, list[dict[str, Any]]]
) -> dict[str, dict[str, Any]]:
    card_modes: dict[str, dict[str, Any]] = {}
    # Oldest first, so a workstream's root card stamps its mode before any follow-up card.
    for r in reversed(rows):
        mode = parse_workstream_mode(r, runs_by_task.get(r["id"], [])) if r.get("tenant") else None
        if mode is not None:
            tenant_modes = card_modes.setdefault(str(r["tenant"]), {"kind": mode["kind"], "report_path": None})
            if tenant_modes["kind"] == mode["kind"] and not tenant_modes["report_path"]:
                tenant_modes["report_path"] = mode["report_path"]
    return card_modes


def _thread_card(
    r: dict[str, Any], st: str, runs: list[dict[str, Any]], parents: list[str], now_ts: float
) -> dict[str, Any]:
    created = r.get("created_at")
    completed = r.get("completed_at")
    elapsed = None
    if created:
        end = float(completed) if completed else now_ts
        elapsed = max(0, int(end - float(created)))
    phase = classify_phase(r)
    verdict = _card_verdict(phase, st, runs)
    panel_tag = parse_panel_tag(r.get("body")) if phase in _VERIFY_PHASES else None
    arena_tag = parse_arena_tag(r.get("body"))
    pr_ref, local_target = _card_targets(r, runs)
    return {
        "id": r["id"],
        "title": r["title"],
        "status": st,
        "phase": phase,
        "tenant": r.get("tenant"),
        "parents": parents,
        "model": r.get("model_override"),
        "provider": r.get("provider_override"),
        "block_kind": r.get("block_kind"),
        "block_reason": r.get("result") if st in ("blocked", "triage") else None,
        "pr": pr_ref,
        "local_target": local_target,
        "runs": len(runs),
        "elapsed_seconds": elapsed,
        "created_at": created,
        "completed_at": completed,
        "started_at": r.get("started_at"),
        "session_id": r.get("session_id"),
        "active_duration_seconds": _active_duration_seconds(runs, now_ts),
        "verdict": verdict,
        "summary": _card_summary(r, st, runs),
        "last_outcome": runs[-1].get("outcome") if runs else None,
        "last_error": _card_last_error(r, st, runs),
        "panel_id": (panel_tag or {}).get("panel_id"),
        "panel_vendor": (panel_tag or {}).get("vendor"),
        "arena_id": (arena_tag or {}).get("arena_id"),
        "arena_role": (arena_tag or {}).get("role"),
        "arena_slot": (arena_tag or {}).get("slot"),
        "arena_vendor": (arena_tag or {}).get("vendor"),
        "arena_target": (arena_tag or {}).get("target"),
    }


def _query_thread_task_rows(
    conn: sqlite3.Connection, *, session_id: Optional[str], tenant: Optional[str], assignee: str, limit: int
) -> list[dict[str, Any]]:
    """Newest-first card rows scoped to ``tenant`` (or the chat ``session_id``) for ``assignee``."""
    where = ["assignee = ?"]
    params: list[Any] = [assignee]
    if tenant:
        where.append("tenant = ?")
        params.append(tenant)
    elif session_id:
        _session_scope(conn, session_id, where, params)

    task_cols = _table_columns(conn, "tasks")
    task_extra = ", last_failure_error" if "last_failure_error" in task_cols else ""
    return [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT id, title, assignee, status, tenant, session_id, skills,
                   model_override, provider_override, block_kind,
                   created_at, started_at, completed_at, result, body{task_extra}
              FROM tasks
             WHERE {' AND '.join(where)}
             ORDER BY created_at DESC
             LIMIT ?
            """,
            [*params, int(limit)],
        ).fetchall()
    ]


def _build_thread_cards(
    rows: list[dict[str, Any]],
    runs_by_task: dict[str, list[dict[str, Any]]],
    parents_by_child: dict[str, list[str]],
) -> dict[str, Any]:
    """``{cards, counts}`` with status, rejected/inconclusive verdict, and attention counts."""
    counts = _empty_counts()
    cards: list[dict[str, Any]] = []
    now_ts = time.time()
    for r in rows:
        st = str(r.get("status") or "")
        if st in counts:
            counts[st] += 1
        card = _thread_card(r, st, runs_by_task.get(r["id"], []), parents_by_child.get(r["id"], []), now_ts)
        if card["verdict"] in _REJECT_VERDICTS:
            counts["rejected"] += 1
        elif card["verdict"] in _INCONCLUSIVE_VERDICTS:
            counts["inconclusive"] += 1
        cards.append(card)
    counts["attention"] = (
        counts["blocked"] + counts["triage"] + counts["rejected"] + counts["inconclusive"]
    )
    counts["total"] = len(cards)
    return {"cards": cards, "counts": counts}


def _thread_card_rows(
    db_path: Path,
    *,
    session_id: Optional[str],
    tenant: Optional[str],
    assignee: str,
    limit: int,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """``({cards, counts}, {tenant: card-stamped mode})`` from a read-only `kanban.db` connection."""
    empty: tuple[dict[str, Any], dict[str, dict[str, Any]]] = ({"cards": [], "counts": _empty_counts()}, {})
    conn = _open_ro(db_path)
    if conn is None:
        return empty

    try:
        with closing(conn):
            rows = _query_thread_task_rows(conn, session_id=session_id, tenant=tenant, assignee=assignee, limit=limit)
            task_ids = [r["id"] for r in rows]
            runs_by_task: dict[str, list[dict[str, Any]]] = {}
            parents_by_child: dict[str, list[str]] = {}
            if task_ids:
                runs_by_task = load_runs_by_task(conn, task_ids)
                parents_by_child = _card_parents(conn, task_ids)
            card_modes = _stamp_card_modes(rows, runs_by_task)
            return _build_thread_cards(rows, runs_by_task, parents_by_child), card_modes
    except sqlite3.Error:
        return empty
