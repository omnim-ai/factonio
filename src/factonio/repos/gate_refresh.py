"""Bounded, deduplicated Merge Gate refresh (I/O shell over `inspect_pr_gate` and `trail.gate_snapshots`).

`refresh_change_gate` backs the manual ``POST /changes/{slug}/{change_id}/refresh-gate`` route and the background
worker alike: concurrent refreshes of one ``(repo_slug, change_id)`` (`GateKey`: on its fork, with that ``target_repo``) share a single in-flight forge query
(`_INFLIGHT`), live queries are capped by `REFRESH_SLOTS` (`MAX_WORKERS`) and a caller never waits longer than
`REFRESH_TIMEOUT_S`. `kick_gate_refresh_if_due` is strictly non-blocking: it filters out local-forge, merged / closed
and fresh targets (`trail.is_gate_snapshot_due`) and starts at most one daemon worker draining up to `BATCH_LIMIT`.
Every settled refresh persists one snapshot (`capture_change_gate_snapshot`): the query's result, or a fail-closed
error snapshot when the caller timed out or the query raised; a refresh whose snapshot did not persist fails closed.
A flight abandoned on timeout never writes its late result over that error snapshot.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from datetime import datetime, timezone
from types import ModuleType
from typing import Any, Iterable, Mapping, NamedTuple, Optional

from ..foundation.vocabulary import on_fork
from ..summaries.worker import InFlightSlots, bounded_timeout
from ..trail import best_effort, is_gate_snapshot_due, public_gate_snapshot, read_gate_snapshot
from ..trail.gate_snapshots import GATE_FORGES, SnapshotUnsaved, build_gate_snapshot, classify_gate_error
from ..trail.live_progress import canonical_repo_key, iso_utc
from .pr_gate import capture_change_gate_snapshot

logger = logging.getLogger(__name__)

MAX_WORKERS = 2
BATCH_LIMIT = 4
REFRESH_TIMEOUT_S = 30.0
REFRESH_SLOTS = InFlightSlots(MAX_WORKERS)
_SETTLED_STATES = ("merged", "closed")

GateKey = tuple[str, int, Optional[str]]  # the Repository slug, the Change number and, for one on its fork, the fork


class RefreshResult(NamedTuple):
    ok: bool
    snapshot: Optional[dict[str, Any]]
    error: Optional[str]


class UnsavedRefresh(RefreshResult):
    """The forge answered, but its answer could not be saved: the stores failed, not the forge."""


class _RefreshFlight:
    """One in-flight forge query; joiners wait on ``done`` and read ``result``. ``lock`` serializes settlement, so
    exactly one of the query and a timed-out caller persists the snapshot (``settled``). ``repo_slug`` is the spelling the
    Repository was asked for with; after ``deadline`` (monotonic) its settlement waits for no store lock."""

    def __init__(self, repo_slug: str, timeout_s: float) -> None:
        self.repo_slug = repo_slug
        self.deadline = time.monotonic() + timeout_s
        self.done = threading.Event()
        self.lock = threading.Lock()
        self.settled = False
        self.result = RefreshResult(False, None, "Merge Gate refresh did not finish")


_LOCK = threading.Lock()
_INFLIGHT: dict[GateKey, _RefreshFlight] = {}
_WORKER: dict[str, Optional[threading.Thread]] = {"thread": None}
_TIMED_OUT = "Merge Gate refresh timed out"
_UNSAVED = "Merge Gate snapshot could not be saved"
_UNSAVED_MERGE = "The Change is merged, but its Merge Gate snapshot could not be saved"


def _facade() -> ModuleType:
    return sys.modules[__name__.rpartition(".")[0]]


def _public_error(gate: Mapping[str, Any]) -> str:
    """A fixed, barrier-safe error line (never the raw forge output)."""
    return f"Merge Gate refresh failed ({classify_gate_error(gate.get('error'))})"


def _target_facts(key: GateKey) -> dict[str, Any]:
    return {} if key[2] is None else {"target": "integration", "target_repo": key[2]}


def _unsaved_snapshot(key: GateKey, source: str, gate: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The in-memory fail-closed error snapshot (checks cleared, ``last_ok_at`` kept) of a refresh whose own snapshot
    did not persist; ``None`` without a stored snapshot to take the Change's identity from."""
    previous = read_gate_snapshot(*key)
    if previous is None:
        return None
    reason = gate.get("error") if gate.get("ok") is not True else _UNSAVED
    return public_gate_snapshot(build_gate_snapshot(
        {"ok": False, "repo": previous["repo"], "error": reason, **_target_facts(key)}, repo_slug=previous["repo_slug"],
        forge=previous["forge"], change_id=key[1], url=previous.get("url"),
        entry_has_required_checks=previous.get("has_required_checks"), source=source,
        checked_at=iso_utc(datetime.now(timezone.utc)), previous=previous,
    ))


def _settle(flight: _RefreshFlight, gate: Mapping[str, Any], key: GateKey, source: str,
            error: Optional[str] = None, *, wait: bool = True) -> bool:
    """Persist ``gate`` as the Change's snapshot and resolve ``flight`` with that fresh snapshot, unless it is already
    settled. A snapshot that did not persist fails closed (`_unsaved_snapshot`): the stored file may still hold an
    older healthy result, so it is never read back as this refresh's result. ``False``: without ``wait``, while another
    thread is settling it."""
    if not flight.lock.acquire(blocking=wait):
        return False
    try:
        if flight.settled:
            return True
        flight.settled = True
        ok = answered = gate.get("ok") is True
        unsaved = _UNSAVED_MERGE if gate.get("state") == "MERGED" else _UNSAVED
        try:
            try:
                with best_effort(flight.deadline - time.monotonic()):
                    captured = capture_change_gate_snapshot(flight.repo_slug, key[1], {**gate, **_target_facts(key)}, source=source, strict=True)
            except SnapshotUnsaved:
                captured = None
            public = public_gate_snapshot(captured) if captured is not None else None
            if public is None:
                public = _unsaved_snapshot(key, source, gate)
                ok, error = False, error if not ok else unsaved
        except Exception as exc:  # settlement never raises into the route or the worker loop
            logger.debug("factonio gate refresh: snapshot unavailable: %s", exc)
            ok, public, error = False, None, error if not ok else unsaved
        settled = UnsavedRefresh if answered and not ok else RefreshResult
        flight.result = settled(ok, public, None if ok else (error or _public_error(gate)))
        return True
    finally:
        flight.lock.release()


def _run_flight(flight: _RefreshFlight, key: GateKey, source: str) -> None:
    try:
        try:
            gate = _facade().inspect_pr_gate(
                flight.repo_slug, key[1], check_trunk_drift=False, fetch=False, record_trail=False, source=None,
            ) if key[2] is None else _facade().inspect_fork_change(flight.repo_slug, *key[1:])
        except Exception as exc:  # a refresh never raises into the route or the worker loop
            logger.debug("factonio gate refresh failed: %s", exc)
            gate = {"ok": False, "error": "query failed"}
        finally:
            REFRESH_SLOTS.release()
        _settle(flight, gate if isinstance(gate, Mapping) else {"ok": False, "error": "query failed"},
                key, source)
    finally:
        with _LOCK:
            _INFLIGHT.pop(key, None)
        flight.done.set()


def _lead(flight: _RefreshFlight, key: GateKey, source: str) -> None:
    """Start ``flight``'s query on a daemon thread holding one slot; resolve it at once when every slot is busy."""
    if not REFRESH_SLOTS.try_acquire():
        flight.result = RefreshResult(False, None, "Merge Gate refresh is busy; try again shortly")
        flight.settled = True
        with _LOCK:
            _INFLIGHT.pop(key, None)
        flight.done.set()
        return
    thread = threading.Thread(target=_run_flight, args=(flight, key, source),
                              name="factonio-gate-refresh", daemon=True)
    try:
        thread.start()
    except RuntimeError:
        _run_flight(flight, key, source)


def refresh_change_gate(repo_slug: str, change_id: int, *, source: str = "manual_refresh",
                        timeout_s: float = REFRESH_TIMEOUT_S, target_repo: Optional[str] = None) -> RefreshResult:
    """``(ok, public snapshot | None, barrier-safe error | None)`` of one live Merge Gate query.

    ``target_repo`` names the integration fork that has the Change; without it, it is the Repository's own.
    Joins the in-flight query of the same `GateKey` instead of starting another; waits at most
    ``timeout_s`` (clamped to `REFRESH_TIMEOUT_S`), after which the flight settles as a persisted fail-closed
    ``unreachable`` error snapshot (checks cleared, ``last_ok_at`` kept) that its late query result never replaces. An answer
    that is still being saved by then is an `UnsavedRefresh`."""
    timeout_s = bounded_timeout(timeout_s, REFRESH_TIMEOUT_S)
    key = (canonical_repo_key(repo_slug), int(change_id), target_repo and target_repo.lower())
    with _LOCK:
        flight = _INFLIGHT.get(key)
        leader = flight is None
        if flight is None:
            flight = _INFLIGHT[key] = _RefreshFlight(repo_slug, timeout_s)
    if leader:
        _lead(flight, key, source)
    if not flight.done.wait(timeout_s) and not _settle(
            flight, {"ok": False, "error": _TIMED_OUT}, key, source, error=_TIMED_OUT, wait=False):
        return UnsavedRefresh(False, _unsaved_snapshot(key, source, {"ok": True}), _UNSAVED)
    return flight.result


def _due_target(target: Any, now: datetime) -> Optional[GateKey]:
    """The key of an open, remote target whose snapshot is missing or stale, else ``None``."""
    if not isinstance(target, Mapping) or target.get("forge") not in GATE_FORGES:
        return None
    slug, change_id, fork = target.get("repo_slug"), target.get("change_id"), None
    if not isinstance(slug, str) or type(change_id) is not int or change_id < 1:
        return None
    if target.get("merged") is True or target.get("state") in _SETTLED_STATES:
        return None
    if on_fork(target):
        fork = str(target.get("target_repo") or "").lower()
        if not fork:
            return None
    snapshot = read_gate_snapshot(slug, change_id, fork)
    if snapshot is not None and snapshot.get("state") in _SETTLED_STATES:
        return None
    head = target.get("head_sha") if isinstance(target.get("head_sha"), str) else None
    return (slug, change_id, fork) if is_gate_snapshot_due(snapshot, now, head_sha=head) else None


def _drain(batch: list[GateKey]) -> None:
    for slug, change_id, fork in batch:
        if fork is None:
            refresh_change_gate(slug, change_id, source="background_refresh")
        else:
            refresh_change_gate(slug, change_id, source="background_refresh", target_repo=fork)


def kick_gate_refresh_if_due(targets: Iterable[Any], *, now: Optional[datetime] = None) -> Optional[threading.Thread]:
    """Start one daemon worker refreshing up to `BATCH_LIMIT` due targets (``{forge, repo_slug, change_id,
    target?, target_repo?, head_sha?, state?, merged?}``); ``None`` when nothing is due or a worker is already running. Never blocks on the
    forge and never raises."""
    try:
        moment = now or datetime.now(timezone.utc)
        batch: list[GateKey] = []
        for target in targets:
            due = _due_target(target, moment)
            if due is not None and due not in batch and (canonical_repo_key(due[0]), *due[1:]) not in _INFLIGHT:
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
