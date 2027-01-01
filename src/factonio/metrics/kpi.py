"""Board activity and immutable delivery, review and landing measurements."""

from __future__ import annotations

import sqlite3
import statistics
import time
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Mapping

from .. import ledger
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN, WORKSTREAM_SELECT, chunked_in_query, open_kanban_ro, read_snapshot,
    resolve_kanban_db_path, table_columns,
)
from ..foundation.validators import is_full_sha
from ..foundation.vocabulary import RANGE_SECONDS, SPECIALIST_PHASE, WORKER_PROFILE, StateUnknown, parse_iso
from ..ledger.landings import landing_rows
from ..verification.panel import classify_phase
from ..verification.retry_charges import UNKNOWN_RETRIES, RetryRecords, unit_reruns
from ..verification.rounds import RERUN_CHARGE

Row = dict[str, Any]
_PHASES = ("define", "design", "build", "verify-code", "verify-behavior")
_EXPECTED_HEAD_PREFIX = "- Expected HEAD SHA: `"


def card_expected_head(card: Mapping[str, Any]) -> str | None:
    """The one full SHA the Code Check Card's stamp binds; conflicting stamps give no answer."""
    stamps = {line[len(_EXPECTED_HEAD_PREFIX):] for line in str(card.get("body") or "").splitlines()
              if line.startswith(_EXPECTED_HEAD_PREFIX)}
    value = stamps.pop() if len(stamps) == 1 else ""
    return value[:-1].lower() if value.endswith("`") and is_full_sha(value[:-1]) else None


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(values) - 1, max(0, round(pct / 100 * (len(values) - 1))))
    return round(ordered[idx], 1)


def default_kanban_db_path(board: str | None = None) -> Path:
    return resolve_kanban_db_path(board)


def metric_tasks(conn: sqlite3.Connection, *, assignee: str, workstream: str | None, cutoff: float | None,
                 history: list[Row] | None = None) -> list[Row]:
    """Board activity, including specialist Cards only in the performance history."""
    where, params = ["assignee = ?"], [assignee]
    if workstream:
        where.append(f"{KANBAN_WORKSTREAM_COLUMN} = ?")
        params.append(workstream)
    if cutoff is not None:
        where.append("created_at >= ?")
        params.append(str(cutoff))
    rows = [dict(r) for r in conn.execute(
        f"SELECT id, title, status, {WORKSTREAM_SELECT}, skills, created_at, completed_at, consecutive_failures, result, body "
        f"FROM tasks WHERE {' AND '.join(where)} ORDER BY created_at, rowid", params)]
    if history is not None:
        history.extend(rows)
    return [t for t in rows if classify_phase(t) != SPECIALIST_PHASE]


def metric_runs(conn: sqlite3.Connection, task_ids: list[Any]) -> dict[str, list[Row]]:
    runs: dict[str, list[Row]] = {}
    columns = table_columns(conn, "task_runs")
    optional = "".join(f", {name}" for name in ("error", "profile") if name in columns)
    for r in chunked_in_query(conn, f"SELECT id, task_id, started_at, ended_at, outcome, metadata{optional} FROM task_runs"
                             " WHERE task_id IN ({placeholders}) ORDER BY id ASC", task_ids):
        runs.setdefault(r["task_id"], []).append(dict(r))
    return runs


def phase_active_seconds(t: Row, runs: list[Row]) -> float:
    seconds = sum(float(r["ended_at"]) - float(r["started_at"]) for r in runs
                  if r.get("started_at") and r.get("ended_at") and r["ended_at"] >= r["started_at"])
    if seconds <= 0 and t.get("completed_at") and t.get("created_at"):
        return max(0.0, float(t["completed_at"]) - float(t["created_at"]))
    return seconds


def _measured_report(event: ledger.Event, opened: ledger.Event) -> ledger.Event:
    """A handoff for another target cannot be counted for this round, including in panel consensus."""
    from dataclasses import replace
    from ..verification.review_record import matches_target
    if (event.data.get("verdict") in ("pass", "reject", "inconclusive")
            and matches_target(opened, event.data)):
        return event
    return replace(event, data=dict(event.data, verdict="inconclusive"))


def reported_checks(records: RetryRecords) -> Iterator[tuple[str, str, float, str]]:
    """Historical votes, dated by worker handoff even if the corresponding Card disappeared."""
    for stream, units in (records.rounds or {}).items():
        for history in units.values():
            for review in history:
                if review.opened.data.get("blackbox_mode") == "mechanical_only":
                    yield stream, "behavior", parse_iso(review.opened.at).timestamp(), "pass"
                for check in review.checks:
                    if check.report:
                        yield stream, check.lane, parse_iso(check.report.at).timestamp(), check.report.data["verdict"]


def executed_units(records: RetryRecords, *, workstream: str | None = None,
                   cutoff: float | None = None) -> list[tuple[str, int, int]]:
    """Stream, first delivery and budgeted executions. Filter each spend at its own date, never by surviving Cards."""
    out = []
    for stream, groups in (records.histories or {}).items():
        if workstream and workstream != stream:
            continue
        for unit, group in groups.items():
            ordinary = group.ordinary
            if not ordinary:
                continue
            window = [a for a in ordinary if cutoff is None or a.delivery.data["result"]["created_at"] >= cutoff]
            reruns = unit_reruns(records, stream, unit)
            try:
                count = sum(cutoff is None or datetime.fromisoformat(r["ts"]).timestamp() >= cutoff for r in reruns)
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise StateUnknown(UNKNOWN_RETRIES) from exc
            if window or count:
                spent = sum(a.start.data["charge"] for a in window) + count * RERUN_CHARGE
                out.append((stream, ordinary[0].delivery.data["result"]["created_at"], 1 + spent))
    return out


def event_histories(workstream: str | None, damaged: set[str] | None = None) -> dict[str, list[ledger.Event]]:
    if workstream:
        return {workstream: ledger.read(workstream)}
    return ledger.histories(tuple(ledger.TYPES), damaged=damaged)


def _phase(event: ledger.Event, phases: dict[str, str]) -> str:
    if event.type in ("note.recorded", "observation.recorded") and isinstance(event.data.get("phase"), str) and event.data["phase"]:
        return str(event.data["phase"])
    family = event.type.partition(".")[0]
    if family in ("round", "check"):
        return "verify"
    if family in ("plan", "request"):
        return "build" if event.data.get("skip_define") else "define"
    if family == "attempt":
        return "build"
    kind = event.data.get("kind")
    if isinstance(kind, str):
        if kind.startswith(("land", "finish_land", "absorbed", "publish", "close_change")):
            return "merge"
        categories = {"review": "verify", "specialist": "verify", "checks": "verify", "build": "build",
                      "assessment": "build", "design": "design", "harness": "harness", "issue": "intake",
                      "bootstrap": "harness", "skill": "eval", "plan": "define"}
        if phase := categories.get(kind.partition("_")[0]):
            return phase
    return phases.get(event.cause or "", "gate")


def measurement_records(histories: Mapping[str, list[ledger.Event]]) -> tuple[RetryRecords, list[ledger.Event]]:
    """Separate untrusted fast paths for counting only. Never supply these records to a gate."""
    from ..verification.review_record import mechanical_matches
    trusted = {}
    damaged: list[ledger.Event] = []
    for name, events in histories.items():
        done = {e.cause for e in events if e.type == "action.settled" and e.data.get("outcome") == "done"}
        sent = {e.cause: e for e in events if e.id in done and e.type == "action.requested" and e.data.get("kind") == "review_cards"}
        rounds = {e.id: e for e in events if e.type == "round.opened"}
        invalid = {key for key, e in rounds.items() if (action := sent.get(key))
                   and (e.data.get("blackbox_mode") == "mechanical_only" or "target" in action.data)
                   and not mechanical_matches(e, action)}
        damaged.extend(rounds[key] for key in invalid)
        trusted[name] = [_measured_report(e, rounds[e.cause]) if e.type == "check.reported" and e.cause else e
                         for e in events if e.id not in invalid and e.cause not in invalid]
    return RetryRecords.from_events(trusted), damaged


def measures(events: list[ledger.Event], cutoff: float | None = None, *, checks: bool = True) -> Counter[str]:
    """One stream's additive terms. Validate deliveries and the entire roster before counting any vote."""
    if not events:
        return Counter()
    name = events[0].stream
    from ..ledger.plans import governing_plan
    records, invalid = measurement_records({name: events})
    origin = governing_plan(events).origin
    counts: Counter[str] = Counter()
    phases: dict[str, str] = {}
    seen: set[str] = set()
    superseded: set[str] = set()
    for event in events:
        phase = phases[event.id] = _phase(event, phases)
        if cutoff is not None and parse_iso(event.at).timestamp() < cutoff:
            continue
        counts["events"] += 1
        if event.cause in seen and event.data.get("correction") and event.type in ("note.recorded", "observation.recorded"):
            superseded.add(event.cause)
        seen.add(event.id)
        counts[f"phase:{phase}"] += 1
        if event is origin:
            counts["workstreams"] = 1
            if event.data.get("escaped_from"):
                counts["escapes"] += 1
    counts["superseded"] = len(superseded)
    for _, _, n in executed_units(records, cutoff=cutoff):
        counts["units"] += 1
        counts["retries"] += n - 1
        counts["reworked"] += int(n > 1)
    if checks:
        _count_checks(counts, records, name, cutoff, invalid)
    return counts


def _count_checks(counts: Counter[str], records: RetryRecords, name: str, cutoff: float | None,
                  invalid: list[ledger.Event]) -> None:
    for damaged in invalid:
        if cutoff is None or parse_iso(damaged.at).timestamp() >= cutoff:
            counts["behavior_inconclusive"] += 1
            counts.setdefault("mechanical_only", 0)
    for _, lane, at, vote in reported_checks(records):
        if cutoff is None or at >= cutoff:
            counts[f"{lane}_{vote}"] += 1
    for history in (records.rounds or {}).get(name, {}).values():
        for review in history:
            if cutoff is not None and parse_iso(review.opened.at).timestamp() < cutoff:
                continue
            if review.opened.data.get("blackbox_mode") == "mechanical_only":
                counts["mechanical_only"] += 1
            if review.panel:
                counts["panels_total"] += 1
                counts["panels_" + review.panel["consensus"]] += 1
                counts["panels_disagreements"] += int(review.panel["has_disagreement"])


def _ratio(n: int, total: int, digits: int = 3) -> float | None:
    return round(n / total, digits) if total else None


def quality(counts: Counter[str]) -> Row:
    verification = {}
    for lane in ("code", "behavior"):
        votes: Row = {k: counts[f"{lane}_{k}"] for k in ("pass", "reject", "inconclusive")}
        votes["pass_rate"] = _ratio(votes["pass"], sum(votes.values()))
        verification[lane] = votes
    if "mechanical_only" in counts:
        verification["behavior"]["mechanical_only"] = counts["mechanical_only"]
    verified = max(counts["code_pass"], counts["behavior_pass"])
    total, retries, reworked = counts["units"], counts["retries"], counts["reworked"]
    return dict(verification=verification, verification_panels={k: counts["panels_" + k] for k in
                ("total", "pass", "reject", "inconclusive", "pending", "disagreements")},
                escapes=dict(count=counts["escapes"], verified_total=verified, escape_rate=_ratio(counts["escapes"], verified)),
                rework=dict(cards_with_rework=reworked, units_total=total, units_with_retries=reworked, total_retries=retries,
                            first_pass_rate=_ratio(total - reworked, total), avg_retries_per_unit=_ratio(retries, total, 2),
                            avg_executions_per_unit=_ratio(total + retries, total, 2)))


def compute_metrics(db_path: Path, *, range_key: str = "30d", workstream: str | None = None,
                    assignee: str = WORKER_PROFILE, now: float | None = None) -> Row:
    if range_key not in RANGE_SECONDS:
        raise ValueError(f"Unsupported range {range_key!r} (expected one of {', '.join(RANGE_SECONDS)})")
    window = RANGE_SECONDS[range_key]
    cutoff = (time.time() if now is None else now) - window if window is not None else None
    damaged: set[str] = set()
    try:
        streams = event_histories(workstream, damaged)
    except (StateUnknown, sqlite3.Error, OSError):
        damaged.add(workstream or "*")
        streams = {}
    counts: Counter[str] = Counter()
    by_stream = {}
    landings = []
    for name, events in streams.items():
        try:
            part = measures(events, cutoff, checks=assignee == WORKER_PROFILE)
            landings.extend(landing_rows([events], complete=True))
        except (StateUnknown, KeyError, TypeError, ValueError, AttributeError, OverflowError):
            damaged.add(name)
            continue
        counts.update(part)
        if part["events"]:
            by_stream[name] = part["events"]
    result = quality(counts)
    if damaged:
        result["unreadable_workstreams"] = sorted(damaged)
        for group in (*result["verification"].values(), result["escapes"], result["verification_panels"], result["rework"]):
            group.update(dict.fromkeys(group))
    result.update(range=range_key, workstream=workstream,
                  trail=dict(decision_count=counts["events"], active_count=counts["events"] - counts["superseded"],
                             superseded_count=counts["superseded"],
                             by_workstream=by_stream, by_phase={k[6:]: n for k, n in counts.items() if k.startswith("phase:")}),
                  history=dict(snapshot_count=len(landings), latest_ts=max((r["ts"] for r in landings), default=None)))
    if damaged:
        result["trail"].update(decision_count=None, active_count=None, superseded_count=None, by_phase=None)
        result["history"].update(snapshot_count=None, latest_ts=None)
    try:
        return _activity(result, db_path, assignee, workstream, cutoff)
    except (sqlite3.Error, OSError, StateUnknown, KeyError, TypeError, ValueError, OverflowError):
        result["totals"] = dict.fromkeys(("cards", "workstreams", "done", "running", "blocked", "triage"))
        result["phases"] = {p: dict.fromkeys(("count", "done", "p90_seconds", "median_seconds")) for p in _PHASES}
        result["rework"] = dict.fromkeys((*result["rework"], "avg_runs_per_build_card"))
        return result


def _activity(result: Row, db_path: Path, assignee: str, workstream: str | None, cutoff: float | None) -> Row:
    tasks: list[Row] = []
    runs: dict[str, list[Row]] = {}
    conn = open_kanban_ro(db_path, strict=True)
    if conn is not None:
        with closing(conn), read_snapshot(conn):
            tasks = metric_tasks(conn, assignee=assignee, workstream=workstream, cutoff=cutoff)
            runs = metric_runs(conn, [t["id"] for t in tasks])
    statuses = Counter(t["status"] for t in tasks)
    result["totals"] = dict(cards=len(tasks), workstreams=len({t["workstream"] for t in tasks if t["workstream"]}),
                            **{k: statuses[k] for k in ("done", "running", "blocked", "triage")})
    phases = {p: [] for p in _PHASES}  # type: dict[str, list[Row]]
    for task in tasks:
        phase = classify_phase(task)
        if phase in phases:
            phases[phase].append(task)
    result["phases"] = {}
    for phase, cards in phases.items():
        done = [c for c in cards if c["status"] == "done"]
        times = [s for c in done if (s := phase_active_seconds(c, runs.get(c["id"], []))) > 0]
        result["phases"][phase] = dict(count=len(cards), done=len(done), p90_seconds=percentile(times, 90),
                                       median_seconds=round(statistics.median(times), 1) if times else None)
    volume = [len(runs[t["id"]]) for t in phases["build"] if runs.get(t["id"])]
    result["rework"]["avg_runs_per_build_card"] = _ratio(sum(volume), len(volume), 2)
    return result
