"""`GET /v2/insights`: one daily bucket series and the KPI tiles folded from it (Humble Object).

Pure core (zero I/O): `card_facts` turns loaded cards and runs into dated facts with the existing `metrics.kpi` rules
(verdicts, `[escape]` cards, Unit retries, active phase durations); `bucket_edges`, `fold_buckets`, `fold_tiles`
and `project` bucket them and fold every tile from that one bucket list, never from a second query.
Thin shell: `load_snapshot` reads `kanban.db`, `trail.db` and `repos.json` read-only once per watermark (memoized);
`insights` filters by repository and projects.
"""

from __future__ import annotations

import bisect
import math
import sqlite3
import statistics
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..config.config import list_repos
from ..foundation.store_kanban import read_snapshot
from ..foundation.vocabulary import VERIFY_PHASES, WORKER_PROFILE
from ..metrics.cards import resolve_workstream_repo
from ..metrics.kpi import metric_runs, metric_tasks, percentile, phase_active_seconds, unit_executions, verdict_key
from ..trail.decisions import workstream_repos_on_conn
from ..verification.panel import card_targets, card_verdict, classify_phase, parse_unit_slug
from . import memo
from .watermark import STORE_UNAVAILABLE, StoreUnavailableError, has_table, open_kanban, open_trail, read_watermark

RANGES: tuple[str, ...] = ("7d", "30d", "all")
DEFAULT_RANGE = "30d"
DAY_MS = 86_400_000
MAX_ALL_BUCKETS = 60
PHASES: tuple[tuple[str, str], ...] = (
    ("define", "Define"), ("design", "Design"), ("build", "Build"), ("verify-code", "Code Check"),
    ("verify-behavior", "Behavior Check"),
)
_PHASE_KEYS = frozenset(p for p, _ in PHASES)


class Fact(NamedTuple):
    """One dated observation: ``kind`` is ``code`` / ``behavior`` (``value`` 1.0 pass, 0.0 reject or inconclusive),
    ``escape``, ``unit`` (``value`` = executions), ``started`` (a workstream's earliest live card), ``first`` (a
    workstream's earliest card, any status) or ``phase:<phase>`` (``value`` = active seconds)."""

    kind: str
    ts_ms: int
    workstream: Optional[str]
    value: float


class UnknownRepoError(ValueError):
    """The ``repo`` filter names no registered repository slug."""


# --- pure core ------------------------------------------------------------------------------------------------


def _ms(value: Any) -> Optional[int]:
    """Epoch seconds -> integer milliseconds; ``None`` for a missing, boolean, non-numeric or non-finite value."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return int(value * 1000)


def _workstream(task: Mapping[str, Any]) -> Optional[str]:
    value = task.get("workstream")
    return value if isinstance(value, str) and value else None


def _unit_facts(builds: Sequence[dict[str, Any]], runs_by_task: Mapping[str, list[dict[str, Any]]]) -> list[Fact]:
    """One ``unit`` fact per executed Build Unit (`kpi.unit_executions`), dated by its earliest counted Build card
    (a cancelled card that never ran is not counted, as in `verification.panel.summarize_unit_retries`)."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for task in builds:
        slug = parse_unit_slug(task.get("body"))
        key = (str(task.get("workstream") or ""), slug) if slug is not None else ("#card", str(task["id"]))
        groups.setdefault(key, []).append(task)
    out = []
    for group in groups.values():
        dated = [ms for ms in (_ms(t.get("created_at")) for t in group
                               if str(t.get("status") or "").lower() != "cancelled" or runs_by_task.get(t["id"]))
                 if ms is not None]
        for executions in unit_executions(group, runs_by_task) if dated else []:
            out.append(Fact("unit", min(dated), _workstream(group[0]), float(executions)))
    return out


def _card_fact(task: dict[str, Any], runs: list[dict[str, Any]]) -> list[Fact]:
    """The verdict, escape and phase-duration facts of one card."""
    ws, status, phase = _workstream(task), str(task.get("status") or ""), classify_phase(task)
    created, completed = _ms(task.get("created_at")), _ms(task.get("completed_at"))
    out = []
    if created is not None and str(task.get("title") or "").lower().startswith("[escape]"):
        out.append(Fact("escape", created, ws, 1.0))
    # A not-yet-done Verify card can already carry a verdict (blocked -> inconclusive, changes requested -> reject).
    verdict_at = next((ms for ms in (completed, _ms(runs[-1].get("ended_at")) if runs else None, created)
                       if ms is not None), None)
    if phase in VERIFY_PHASES and verdict_at is not None:
        key = verdict_key(card_verdict(phase, status, runs))
        if key is not None:
            out.append(Fact("code" if phase == "verify-code" else "behavior", verdict_at, ws, float(key == "pass")))
    at = completed if completed is not None else created
    if phase in _PHASE_KEYS and status == "done" and at is not None:
        seconds = phase_active_seconds(task, runs)
        if seconds > 0 and math.isfinite(seconds):
            out.append(Fact(f"phase:{phase}", at, ws, seconds))
    return out


def card_facts(tasks: Iterable[dict[str, Any]], runs_by_task: Mapping[str, list[dict[str, Any]]]) -> list[Fact]:
    """Every fact of ``tasks`` (chronological Factonio cards, archived included) and their ``runs_by_task``."""
    facts: list[Fact] = []
    first: dict[Optional[str], int] = {}
    started: dict[str, int] = {}
    builds = []
    for task in tasks:
        ws, created = _workstream(task), _ms(task.get("created_at"))
        if created is not None:
            first[ws] = min(first.get(ws, created), created)
            if ws is not None and task.get("status") != "archived":
                started[ws] = min(started.get(ws, created), created)
        if classify_phase(task) == "build":
            builds.append(task)
        facts += _card_fact(task, runs_by_task.get(task["id"], []))
    facts += _unit_facts(builds, runs_by_task)
    facts += [Fact("started", ms, ws, 1.0) for ws, ms in started.items()]
    facts += [Fact("first", ms, ws, 0.0) for ws, ms in first.items()]
    return facts


def for_repo(facts: Iterable[Fact], workstream_repos: Mapping[str, Optional[str]], repo: str) -> list[Fact]:
    """``facts`` whose workstream resolves to ``repo`` (``owner/repo``, case-insensitive)."""
    want = repo.lower()
    return [f for f in facts if f.workstream is not None
            and (workstream_repos.get(f.workstream) or "").lower() == want]


def bucket_edges(range_key: str, now_ms: int, first_ms: Optional[int]) -> list[tuple[int, int]]:
    """Contiguous equal-width ``[start_ms, end_ms)`` buckets ending at the end of ``now_ms``'s UTC day: 7 or 30
    daily ones, or for ``all`` at most `MAX_ALL_BUCKETS` whole-day-width ones reaching back to ``first_ms``'s day."""
    end = (now_ms // DAY_MS + 1) * DAY_MS
    if range_key == "all":
        start_day = (min(first_ms, now_ms) // DAY_MS) * DAY_MS if first_ms is not None else end - DAY_MS
        days = (end - start_day) // DAY_MS
        width = -(-days // MAX_ALL_BUCKETS)
        count = -(-days // width)
    elif range_key in ("7d", "30d"):
        width, count = 1, int(range_key[:-1])
    else:
        raise ValueError(f"range must be one of {', '.join(RANGES)}")
    start = end - count * width * DAY_MS
    return [(start + i * width * DAY_MS, start + (i + 1) * width * DAY_MS) for i in range(count)]


def _empty_bucket(start_ms: int, end_ms: int) -> dict[str, Any]:
    return {"start_ms": start_ms, "end_ms": end_ms, "code_check": {"pass": 0, "total": 0},
            "behavior_check": {"pass": 0, "total": 0}, "escapes": {"escaped": 0, "verified": 0},
            "retries": {"retries": 0, "units": 0}, "workstreams_started": 0}


def _add(bucket: dict[str, Any], fact: Fact) -> None:
    if fact.kind in ("code", "behavior"):
        tally = bucket[f"{fact.kind}_check"]
        tally["total"] += 1
        tally["pass"] += int(fact.value == 1.0)
    elif fact.kind == "escape":
        bucket["escapes"]["escaped"] += 1
    elif fact.kind == "unit":
        bucket["retries"]["units"] += 1
        bucket["retries"]["retries"] += max(0, int(fact.value) - 1)
    elif fact.kind == "started":
        bucket["workstreams_started"] += 1


def _index(edges: Sequence[tuple[int, int]], ts_ms: int) -> Optional[int]:
    """The bucket holding ``ts_ms`` (start inclusive, end exclusive), else ``None``."""
    if not edges or not edges[0][0] <= ts_ms < edges[-1][1]:
        return None
    return bisect.bisect_right([start for start, _ in edges], ts_ms) - 1


def fold_buckets(facts: Iterable[Fact], edges: Sequence[tuple[int, int]]) -> list[dict[str, Any]]:
    """The bucket series over ``edges``; each bucket's ``escapes.verified`` is the `kpi` rule
    ``max(Code Check passes, Behavior Check passes)`` of that bucket alone (the tile re-applies it to window sums)."""
    buckets = [_empty_bucket(start, end) for start, end in edges]
    for fact in facts:
        i = _index(edges, fact.ts_ms)
        if i is not None:
            _add(buckets[i], fact)
    for b in buckets:
        b["escapes"]["verified"] = max(b["code_check"]["pass"], b["behavior_check"]["pass"])
    return buckets


TileTerm = Callable[[Sequence[Mapping[str, Any]]], int]


def _sum(section: str, field: Optional[str] = None) -> TileTerm:
    """The window total of one additive bucket field (``bucket[section][field]``, or ``bucket[section]``)."""
    return lambda buckets: sum(b[section] if field is None else b[section][field] for b in buckets)


def _verified(buckets: Sequence[Mapping[str, Any]]) -> int:
    """The `kpi` escape denominator over the whole window: ``max(total Code Check passes, total Behavior Check
    passes)``, so the tile does not depend on bucket width."""
    return max(_sum("code_check", "pass")(buckets), _sum("behavior_check", "pass")(buckets))


# (key, label, window numerator, window denominator) folded from additive bucket fields; a ``None`` denominator
# marks a count tile (``1``).
TILES: tuple[tuple[str, str, TileTerm, Optional[TileTerm]], ...] = (
    ("code_check_pass_rate", "Code Check pass rate", _sum("code_check", "pass"), _sum("code_check", "total")),
    ("behavior_check_pass_rate", "Behavior Check pass rate", _sum("behavior_check", "pass"),
     _sum("behavior_check", "total")),
    ("escape_rate", "Escape rate", _sum("escapes", "escaped"), _verified),
    ("avg_retries", "Avg retries per unit", _sum("retries", "retries"), _sum("retries", "units")),
    ("workstreams_count", "Workstreams started", _sum("workstreams_started"), None),
)


def _ratio(buckets: Sequence[Mapping[str, Any]], num: TileTerm,
           den: Optional[TileTerm]) -> tuple[int, int, Optional[float]]:
    """``(numerator, denominator, numerator / denominator or None when it is 0)`` over ``buckets``."""
    numerator = num(buckets)
    denominator = 1 if den is None else den(buckets)
    return numerator, denominator, (numerator / denominator if denominator else None)


def fold_tiles(buckets: Sequence[Mapping[str, Any]],
               previous: Optional[Sequence[Mapping[str, Any]]]) -> list[dict[str, Any]]:
    """Every tile from ``buckets`` alone: ``value = numerator / denominator`` over the window totals (``None`` when
    the denominator is 0), ``previous`` the same over the preceding window's buckets (``None`` without one) and
    ``delta = value - previous``."""
    tiles = []
    for key, label, num, den in TILES:
        numerator, denominator, value = _ratio(buckets, num, den)
        prior = _ratio(previous, num, den)[2] if previous is not None else None
        delta = value - prior if value is not None and prior is not None else None
        tiles.append({"key": key, "label": label, "value": value, "previous": prior, "delta": delta,
                      "numerator": numerator, "denominator": denominator})
    return tiles


def phase_durations(facts: Iterable[Fact], start_ms: int, end_ms: int) -> list[dict[str, Any]]:
    """Median / p90 active seconds of the done cards of each phase completed in ``[start_ms, end_ms)``."""
    samples: dict[str, list[float]] = {p: [] for p, _ in PHASES}
    for fact in facts:
        phase = fact.kind.removeprefix("phase:")
        if fact.kind.startswith("phase:") and phase in samples and start_ms <= fact.ts_ms < end_ms:
            samples[phase].append(fact.value)
    return [{"phase": p, "label": label, "count": len(samples[p]),
             "median_seconds": round(statistics.median(samples[p]), 1) if samples[p] else None,
             "p90_seconds": percentile(samples[p], 90)} for p, label in PHASES]


def project(facts: Sequence[Fact], *, range_key: str, repo: Optional[str], now_ms: int) -> dict[str, Any]:
    """The `/v2/insights` payload of already repo-filtered ``facts``; ``repo`` is echoed (a registered slug)."""
    first = min((f.ts_ms for f in facts if f.kind == "first"), default=None)
    edges = bucket_edges(range_key, now_ms, first)
    buckets = fold_buckets(facts, edges)
    previous = None
    if range_key != "all":
        span = edges[-1][1] - edges[0][0]
        previous = fold_buckets(facts, [(s - span, e - span) for s, e in edges])
    return {"range": range_key, "repo": repo, "buckets": buckets, "tiles": fold_tiles(buckets, previous),
            "phase_durations": phase_durations(facts, edges[0][0], edges[-1][1]), "generated_ms": now_ms}


# --- thin shell -----------------------------------------------------------------------------------------------


def _cards_by_workstream(tasks: Sequence[dict[str, Any]],
                         runs_by_task: Mapping[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    """``{workstream: cards newest first, each with its ``pr`` / ``local_target``}``."""
    by_ws: dict[str, list[dict[str, Any]]] = {}
    for task in reversed(tasks):
        ws = _workstream(task)
        if ws is not None:
            pr, local = card_targets(task, runs_by_task.get(task["id"], []))
            by_ws.setdefault(ws, []).append({**task, "pr": pr, "local_target": local})
    return by_ws


def _trail_repos(workstreams: Iterable[str]) -> dict[str, str]:
    """Each workstream's newest ``start_workstream`` repo slug, read strictly: an absent `trail.db` (or one without a
    ``decisions`` table) is ``{}``, any read error on an existing one propagates."""
    with open_trail() as conn:
        if conn is None or not has_table(conn, "decisions"):
            return {}
        return workstream_repos_on_conn(conn, workstreams, fail_closed=True)


def _read_snapshot() -> tuple[list[Fact], dict[str, Optional[str]], dict[str, Any]]:
    try:
        repos = list_repos()
        with open_kanban() as conn:
            tasks: list[dict[str, Any]] = []
            runs: dict[str, list[dict[str, Any]]] = {}
            if conn is not None and has_table(conn, "tasks"):
                with read_snapshot(conn):
                    tasks = metric_tasks(conn, assignee=WORKER_PROFILE, workstream=None, cutoff=None)
                    runs = metric_runs(conn, [t["id"] for t in tasks]) if tasks else {}
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc
    if not isinstance(repos, dict):
        raise StoreUnavailableError(STORE_UNAVAILABLE)
    by_ws = _cards_by_workstream(tasks, runs)
    try:
        newest = _trail_repos(sorted(by_ws))
    except (sqlite3.Error, OSError) as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc
    workstream_repos = {ws: resolve_workstream_repo(ws, cards, newest.get(ws), repos) for ws, cards in by_ws.items()}
    return card_facts(tasks, runs), workstream_repos, repos


def load_snapshot() -> tuple[list[Fact], dict[str, Optional[str]], dict[str, Any]]:
    """``(facts, {workstream: owner/repo or None}, registry)`` read-only, memoized per store watermark;
    `StoreUnavailableError` when a store exists but cannot be read."""
    mark = read_watermark()
    return memo.get_or_compute(("insights",), mark.token(), _read_snapshot)


def insights(range_key: str, repo_slug: Optional[str], now_ms: int) -> dict[str, Any]:
    """The `/v2/insights` payload; `UnknownRepoError` for an unregistered ``repo_slug``, `ValueError` for a bad
    ``range_key``, `StoreUnavailableError` for an unreadable store."""
    if range_key not in RANGES:
        raise ValueError(f"range must be one of {', '.join(RANGES)}")
    facts, workstream_repos, registry = load_snapshot()
    if repo_slug is not None:
        entry = registry.get(repo_slug)
        if not isinstance(entry, Mapping):
            raise UnknownRepoError("repo must be a registered repository slug")
        path = entry.get("repo")
        facts = for_repo(facts, workstream_repos, path) if isinstance(path, str) and path else []
    return project(facts, range_key=range_key, repo=repo_slug, now_ms=now_ms)
