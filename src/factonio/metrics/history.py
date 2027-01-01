"""Measurements as of each confirmed landing. No current Card or later handoff can change a point."""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from ..config.config import resolve_repo_slug
from ..foundation.vocabulary import StateUnknown, iso, parse_iso
from ..ledger import Event
from ..ledger.landings import landing_rows
from .kpi import Row, event_histories, measures, quality


def resolve_since(since: Any, *, now: datetime | None = None) -> str | None:
    text = str(since or "").strip()
    if not text or text.lower() == "all":
        return None
    try:
        if re.fullmatch(r"\d{1,5}d", text.lower()):
            return iso((now or datetime.now(timezone.utc)) - timedelta(days=int(text[:-1])))
        return iso(parse_iso(text))
    except (ValueError, OverflowError):
        sample = f" '{text}'" if re.fullmatch(r"\d{1,5}[a-z]", text) else ""
        raise ValueError(f"Invalid since{sample}: expected 1d, 3d, 7d, 30d, 90d, all, or an ISO-8601 timestamp") from None


def _point(row: Row, counts: Counter[str], damaged: set[str]) -> Row:
    q = quality(counts)
    # The board has no immutable historical status or run-duration series.
    point = dict(id=row["id"], ts=row["ts"], workstream=row["workstream"], repo_slug=row["repo_slug"], source="merge",
                range_key="all", workstreams_total=counts["workstreams"], trail_decisions_total=counts["events"],
                cards_total=None, cards_done=None, cards_active=None, cards_blocked=None, avg_runs_per_build_card=None,
                first_pass_rate=q["rework"]["first_pass_rate"], rework_cards=counts["reworked"], total_retries=counts["retries"],
                escape_count=counts["escapes"], verified_total=q["escapes"]["verified_total"], escape_rate=q["escapes"]["escape_rate"],
                **{f"{lane}_{key}": value for lane, votes in q["verification"].items() for key, value in votes.items()},
                **{"panels_" + k: v for k, v in q["verification_panels"].items()})
    if damaged:
        for field in point.keys() - {"id", "ts", "workstream", "repo_slug", "source", "range_key"}:
            point[field] = None
    return point


def metrics_history_payload(*, workstream: str | None = None, repo: str | None = None, source: str | None = None,
                            since: Any = None, limit: int = 100) -> Row:
    """One read. Fold in sequence order and recompute only streams changed since the preceding displayed point."""
    bound = resolve_since(since)
    cap = min(1000, max(1, int(limit)))
    slug = resolve_repo_slug(repo) if repo else None
    damaged: set[str] = set()
    try:
        streams = event_histories(workstream, damaged)
    except (StateUnknown, OSError, sqlite3.Error):
        streams = {}
        damaged.add(workstream or "*")
    rows: list[Row] = []
    for name, history in streams.items():
        try:
            rows.extend(r for r in landing_rows([history], complete=True) if (not bound or r["ts"] >= bound)
                        and (not repo or r["repo_slug"] == (slug or repo)) and (not source or source == "merge"))
        except (StateUnknown, KeyError, TypeError, ValueError, AttributeError, OverflowError):
            damaged.add(name)
    rows.sort(key=lambda r: r["seq"])
    selected = {row["seq"]: row for row in rows[-cap:]}
    prefix: dict[str, list[Event]] = {}
    prior: dict[str, Counter[str]] = {}
    changed: set[str] = set()
    counts: Counter[str] = Counter()
    points = []
    for event in sorted((e for events in streams.values() for e in events), key=lambda e: e.seq):
        prefix.setdefault(event.stream, []).append(event)
        changed.add(event.stream)
        if event.seq not in selected:
            continue
        for name in changed:
            counts.subtract(prior.pop(name, Counter()))
            try:
                prior[name] = measures(prefix[name])
            except (StateUnknown, KeyError, TypeError, ValueError, AttributeError, OverflowError):
                damaged.add(name)
            else:
                counts.update(prior[name])
        changed.clear()
        points.append(_point(selected[event.seq], counts, damaged))
    summary = dict(total=len(rows), snapshot_count=len(rows), first_ts=rows[0]["ts"] if rows else None,
                   latest_ts=rows[-1]["ts"] if rows else None, latest=points[-1] if points else None,
                   by_source={"merge": len(rows)} if rows else {}, by_repo=dict(Counter(r["repo_slug"] for r in rows)),
                   by_workstream=dict(Counter(r["workstream"] for r in rows)))
    result: Row = dict(snapshots=points, summary=summary, filters=dict(workstream=workstream, repo=repo, source=source,
                                                                     since=since, since_ts=bound, limit=cap))
    if damaged:
        result["unreadable_workstreams"] = sorted(damaged)
        summary.update(total=None, snapshot_count=None, first_ts=None, latest_ts=None)
    return result
