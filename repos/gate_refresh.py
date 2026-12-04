"""Bounded, deduplicated Merge Gate refresh (I/O shell over `inspect_pr_gate` and `trail.gate_snapshots`).

`refresh_change_gate` backs the manual ``POST /changes/{slug}/{change_id}/refresh-gate`` route and the background
worker alike: concurrent refreshes of one ``(repo_slug, change_id)`` share a single in-flight forge query
(`_INFLIGHT`), live queries are capped by `REFRESH_SLOTS` (`MAX_WORKERS`) and a caller never waits longer than
`REFRESH_TIMEOUT_S`. `kick_gate_refresh_if_due` is strictly non-blocking: it filters out local-forge, merged / closed
and fresh targets (`trail.is_gate_snapshot_due`) and starts at most one daemon worker draining up to `BATCH_LIMIT`.
Every query persists its own snapshot through `inspect_pr_gate`'s best-effort capture.
"""

from __future__ import annotations

import logging
import sys
import threading
from datetime import datetime, timezone
from types import ModuleType
from typing import Any, Iterable, Mapping, Optional

from ..summaries.worker import InFlightSlots, bounded_timeout
from ..trail import is_gate_snapshot_due, public_gate_snapshot, read_gate_snapshot
from ..trail.gate_snapshots import GATE_FORGES, classify_gate_error
from ..trail.live_progress import canonical_repo_key

logger = logging.getLogger(__name__)

MAX_WORKERS = 2
BATCH_LIMIT = 4
REFRESH_TIMEOUT_S = 30.0
REFRESH_SLOTS = InFlightSlots(MAX_WORKERS)
_SETTLED_STATES = ("merged", "closed")

RefreshResult = tuple[bool, Optional[dict[str, Any]], Optional[str]]


class _RefreshFlight:
    """One in-flight forge query; joiners wait on ``done`` and read ``result``."""

    def __init__(self) -> None:
        self.done = threading.Event()
        self.result: RefreshResult = (False, None, "Merge Gate refresh did not finish")


_LOCK = threading.Lock()
_INFLIGHT: dict[tuple[str, int], _RefreshFlight] = {}
_WORKER: dict[str, Optional[threading.Thread]] = {"thread": None}


def _facade() -> ModuleType:
    return sys.modules[__name__.rpartition(".")[0]]


def _public_error(gate: Mapping[str, Any]) -> str:
    """A fixed, barrier-safe error line (never the raw forge output)."""
    return f"Merge Gate refresh failed ({classify_gate_error(gate.get('error'))})"


def _run_flight(flight: _RefreshFlight, key: tuple[str, int], repo_slug: str, change_id: int, source: str) -> None:
    try:
        gate = _facade().inspect_pr_gate(repo_slug, change_id, check_trunk_drift=False, fetch=False,
                                         record_trail=False, source=source)
        ok = isinstance(gate, Mapping) and gate.get("ok") is True
        public = public_gate_snapshot(read_gate_snapshot(repo_slug, change_id))
        flight.result = (ok, public, None if ok else _public_error(gate if isinstance(gate, Mapping) else {}))
    except Exception as exc:  # a refresh never raises into the route or the worker loop
        logger.debug("factonio gate refresh failed: %s", exc)
        flight.result = (False, None, "Merge Gate refresh failed (query_error)")
    finally:
        REFRESH_SLOTS.release()
        with _LOCK:
            _INFLIGHT.pop(key, None)
        flight.done.set()


def _lead(flight: _RefreshFlight, key: tuple[str, int], repo_slug: str, change_id: int, source: str) -> None:
    """Start ``flight``'s query on a daemon thread holding one slot; resolve it at once when every slot is busy."""
    if not REFRESH_SLOTS.try_acquire():
        flight.result = (False, None, "Merge Gate refresh is busy; try again shortly")
        with _LOCK:
            _INFLIGHT.pop(key, None)
        flight.done.set()
        return
    thread = threading.Thread(target=_run_flight, args=(flight, key, repo_slug, change_id, source),
                              name="factonio-gate-refresh", daemon=True)
    try:
        thread.start()
    except RuntimeError:
        _run_flight(flight, key, repo_slug, change_id, source)


def refresh_change_gate(repo_slug: str, change_id: int, *, source: str = "manual_refresh",
                        timeout_s: float = REFRESH_TIMEOUT_S) -> RefreshResult:
    """``(ok, public snapshot | None, barrier-safe error | None)`` of one live Merge Gate query.

    Joins the in-flight query of the same ``(repo_slug, change_id)`` instead of starting another; waits at most
    ``timeout_s`` (clamped to `REFRESH_TIMEOUT_S`), after which the last stored snapshot is returned with an error."""
    key = (canonical_repo_key(repo_slug), int(change_id))
    with _LOCK:
        flight = _INFLIGHT.get(key)
        leader = flight is None
        if flight is None:
            flight = _INFLIGHT[key] = _RefreshFlight()
    if leader:
        _lead(flight, key, repo_slug, int(change_id), source)
    if not flight.done.wait(bounded_timeout(timeout_s, REFRESH_TIMEOUT_S)):
        stored = public_gate_snapshot(read_gate_snapshot(repo_slug, change_id))
        return False, stored, "Merge Gate refresh timed out"
    return flight.result


def _due_target(target: Any, now: datetime) -> Optional[tuple[str, int]]:
    """``(repo_slug, change_id)`` of an open, remote target whose snapshot is missing or stale, else ``None``."""
    if not isinstance(target, Mapping) or target.get("forge") not in GATE_FORGES:
        return None
    slug, change_id = target.get("repo_slug"), target.get("change_id")
    if not isinstance(slug, str) or type(change_id) is not int or change_id < 1:
        return None
    if target.get("merged") is True or target.get("state") in _SETTLED_STATES:
        return None
    snapshot = read_gate_snapshot(slug, change_id)
    if snapshot is not None and snapshot.get("state") in _SETTLED_STATES:
        return None
    head = target.get("head_sha") if isinstance(target.get("head_sha"), str) else None
    return (slug, change_id) if is_gate_snapshot_due(snapshot, now, head_sha=head) else None


def _drain(batch: list[tuple[str, int]]) -> None:
    for slug, change_id in batch:
        refresh_change_gate(slug, change_id, source="background_refresh")


def kick_gate_refresh_if_due(targets: Iterable[Any], *, now: Optional[datetime] = None) -> Optional[threading.Thread]:
    """Start one daemon worker refreshing up to `BATCH_LIMIT` due targets (``{forge, repo_slug, change_id,
    head_sha?, state?, merged?}``); ``None`` when nothing is due or a worker is already running. Never blocks on the
    forge and never raises."""
    try:
        moment = now or datetime.now(timezone.utc)
        batch: list[tuple[str, int]] = []
        for target in targets:
            due = _due_target(target, moment)
            if due is not None and due not in batch and (canonical_repo_key(due[0]), due[1]) not in _INFLIGHT:
                batch.append(due)
            if len(batch) >= BATCH_LIMIT:
                break
        if not batch:
            return None
        with _LOCK:
            running = _WORKER["thread"]
            if running is not None and running.is_alive():
                return None
            thread = threading.Thread(target=_drain, args=(batch,), name="factonio-gate-refresher", daemon=True)
            _WORKER["thread"] = thread
            thread.start()
        return thread
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        logger.debug("factonio gate refresh kick skipped: %s", exc)
        return None
