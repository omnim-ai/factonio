"""Best-effort model-call observer for ``factonio`` Kanban workers (never a tool, prompt, exporter or gate).

Three public Hermes hooks feed it: ``pre_llm_call`` (a turn started in a session), ``post_compaction`` (a committed
compaction rotated the session) and ``post_api_request`` (a completed model request). Each callback does no I/O and
never waits: it rejects non-worker contexts (`observation.worker_binding`) before copying anything, whitelists scalars
(`observation.call_fact` / `turn_marker` / `rotation`), offers them to a fixed-size queue with ``put_nowait`` and
returns ``None`` (no injected context, directive or changed result). `ObservationHooks` stays inert until all three
are registered (`factonio._register_worker_observation`): a host missing one never observes, rather than miscounting.

One daemon writer thread per process (started on demand, exiting when idle) drains bounded batches in order. It
applies markers to the binding's in-memory `observation.MainLineage`, proves the run against the read-only board
(`store_kanban.query_run_attribution`) and stores primary-loop calls in `observations.db`
(`observation_store.record_calls`). Nothing is retried and no measurement is invented. Evidence that cannot be
stored is kept as a bounded `observation.LostEvent` and recorded as loss once `observation.loss_applies` classifies it
as the run's own:

- a full queue or an unreadable board: classified with the last proven run context, or kept until the board proves
  the run (pending entries are classified only once the queue has drained past them, so their markers are applied);
- a failed store write: the run's own calls, carried to the next successful write (retried on idle polls and before
  the writer exits, so a final batch needs no later traffic);
- pending entries past `PENDING_MAX`: merged by session and turn, then by session (`observation.PendingLoss`), so
  child and fork traffic stays excluded; only evidence of more than `PENDING_MAX` distinct sessions is unclassifiable
  and counted as loss once the run is proven (conservative, never complete).

An ``atexit`` flush bounded by `FLUSH_TIMEOUT_S` keeps a short-lived worker's final calls.
"""

from __future__ import annotations

import atexit
import logging
import os
import queue
import threading
import time
from typing import Any, Callable, Optional, Union

from ..config.config.workers import ctx_profile_name
from ..foundation.store_kanban import query_run_attribution, resolve_env_workstream, resolve_kanban_db_path
from .observation import (
    CallFact,
    LostEvent,
    MainLineage,
    Marker,
    PendingLoss,
    Rotation,
    RunContext,
    TurnMarker,
    WorkerBinding,
    admission_record,
    as_lost,
    call_in_run,
    call_or_lost,
    loss_applies,
    rotation,
    run_context,
    turn_marker,
    worker_binding,
)
from .observation_store import record_calls

logger = logging.getLogger(__name__)

QUEUE_MAX = 256
BATCH_MAX = 64
PENDING_MAX = 256
POLL_S = 0.2
IDLE_EXIT_S = 5.0
FLUSH_TIMEOUT_S = 2.0

Payload = Union[CallFact, LostEvent, Marker]
Item = tuple[WorkerBinding, Payload]
_TRANSIENT = object()  # the board could not be read: neither proof nor disproof of the run


class Observer:
    """The process-wide bounded queue, its single on-demand writer thread and the per-binding loss bookkeeping."""

    def __init__(self, *, write: Callable[..., Any] = record_calls,
                 attribution: Optional[Callable[[WorkerBinding], Any]] = None,
                 clock: Callable[[], float] = time.time, idle_exit_s: float = IDLE_EXIT_S) -> None:
        self.queue: queue.Queue[Item] = queue.Queue(QUEUE_MAX)
        self.lock = threading.Lock()
        # Guarded by ``lock`` (the hook side adds to them on a full queue).
        self.pending: dict[WorkerBinding, PendingLoss] = {}
        self.carried: dict[WorkerBinding, int] = {}
        # Writer thread only.
        self.lineages: dict[WorkerBinding, MainLineage] = {}
        self.contexts: dict[WorkerBinding, RunContext] = {}
        self.thread: Optional[threading.Thread] = None
        self.stopping = False
        self.write, self.clock, self.idle_exit_s = write, clock, idle_exit_s
        self.attribution = attribution or _board_attribution
        self.exit_registered = False

    # --- hook side (no I/O, never blocks) ---

    def offer(self, item: Item) -> None:
        with self.lock:
            try:
                self.queue.put_nowait(item)
            except queue.Full:
                self._defer_locked(item[0], [(as_lost(item[1]), 1)])
            self._ensure_writer()

    def _defer_locked(self, binding: WorkerBinding, events: list[tuple[LostEvent, int]]) -> None:
        pending = self.pending.setdefault(binding, PendingLoss(PENDING_MAX))
        unclassified = sum(pending.add(event, count) for event, count in events)
        if unclassified:
            self.carried[binding] = self.carried.get(binding, 0) + unclassified

    def _ensure_writer(self) -> None:
        if self.stopping or (self.thread is not None and self.thread.is_alive()):
            return
        self.thread = threading.Thread(target=self._run, name="factonio-observation-writer", daemon=True)
        self.thread.start()
        if not self.exit_registered:
            atexit.register(self.flush)
            self.exit_registered = True

    # --- writer side ---

    def _take(self) -> list[Item]:
        try:
            batch = [self.queue.get(timeout=POLL_S)]
        except queue.Empty:
            return []
        while len(batch) < BATCH_MAX:
            try:
                batch.append(self.queue.get_nowait())
            except queue.Empty:
                break
        return batch

    def _should_exit(self, idle_since: float) -> bool:
        with self.lock:
            if not self.queue.empty() or (not self.stopping and self.clock() - idle_since < self.idle_exit_s):
                return False
            self.thread = None
            return True

    def _run(self) -> None:
        idle_since = self.clock()
        while True:
            batch = self._take()
            if batch:
                self._safe(self.drain, batch)
                idle_since = self.clock()
                continue
            # Idle (and before exiting): retry pending and carried loss without waiting for later traffic.
            self._safe(self._settle_pending)
            if self._should_exit(idle_since):
                return

    def _safe(self, step: Callable[..., None], *args: Any) -> None:
        try:
            step(*args)
        except Exception:  # an observer bug must never kill the writer or reach the agent loop
            logger.debug("factonio observation batch skipped")

    def drain(self, batch: list[Item]) -> None:
        """Apply each binding's markers, write its primary calls once per batch, then settle pending loss."""
        groups: dict[WorkerBinding, list[Payload]] = {}
        for binding, payload in batch:
            groups.setdefault(binding, []).append(payload)
        for binding, payloads in groups.items():
            self._write_group(binding, payloads)
        self._settle_pending()

    def _lineage(self, binding: WorkerBinding) -> MainLineage:
        return self.lineages.setdefault(binding, MainLineage())

    def _context(self, binding: WorkerBinding) -> Any:
        """The proven `RunContext`, ``None`` when the board disproves the run, or `_TRANSIENT` when it is unreadable."""
        try:
            task, run, event, generation = self.attribution(binding)
        except Exception:  # missing, locked, damaged or replaced board
            return _TRANSIENT
        admission = admission_record(binding.board, binding.task_id, binding.run_id, event)
        ctx = run_context(binding, task, run, admission, generation)
        if ctx is None or admission is None:
            # A run proven earlier in this process that the board stops proving (rows changed mid-run): its later
            # evidence is loss on the proven run, never silently dropped.
            return _TRANSIENT if binding in self.contexts else None
        self._lineage(binding).admit(admission.session_id)
        self.contexts[binding] = ctx
        return ctx

    def _write_group(self, binding: WorkerBinding, payloads: list[Payload]) -> None:
        lineage = self._lineage(binding)
        for p in payloads:
            if isinstance(p, (TurnMarker, Rotation)):
                lineage.note(p)
        events = [p for p in payloads if isinstance(p, (CallFact, LostEvent))]
        if not events:
            return
        ctx = self._context(binding)
        if ctx is _TRANSIENT:
            self._unreadable_board(binding, [as_lost(p) for p in events])
            return
        if ctx is None:
            return
        facts = [p for p in events if isinstance(p, CallFact) and lineage.is_main(p.session_id, p.turn_id)
                 and call_in_run(ctx, p)]
        lost = sum(loss_applies(lineage, ctx, p) for p in events if isinstance(p, LostEvent))
        lost += lineage.take_overflow()
        if facts or lost:  # a call outside its run or of another agent is not evidence: nothing to store
            self._record(binding, ctx, facts, lost)

    def _unreadable_board(self, binding: WorkerBinding, events: list[LostEvent]) -> None:
        """The batch is lost: classify it with the last proven context of this run, else keep it pending."""
        ctx = self.contexts.get(binding)
        if ctx is None:
            with self.lock:
                self._defer_locked(binding, [(e, 1) for e in events])
            return
        lineage = self._lineage(binding)
        lost = sum(loss_applies(lineage, ctx, e) for e in events) + lineage.take_overflow()
        if lost:
            self._record(binding, ctx, [], lost)

    def _record(self, binding: WorkerBinding, ctx: RunContext, facts: list[CallFact], lost: int) -> None:
        try:
            self.write(ctx, facts, now=self.clock(), lost=lost)
        except Exception:  # locked, damaged or unwritable store: carry the loss, never retry the calls
            with self.lock:
                self.carried[binding] = self.carried.get(binding, 0) + lost + len(facts)

    def _settle_pending(self) -> None:
        """Record pending and carried loss of each binding once the queue has drained past it (so every marker
        queued before a drop has been applied) and the board proves the run; an unreadable board keeps it."""
        with self.lock:
            if not self.queue.empty():
                return
            due = {b: (self.pending.pop(b, None), self.carried.pop(b, 0))
                   for b in set(self.pending) | set(self.carried)}
        for binding, (events, carried) in due.items():
            if events is None and not carried:
                continue
            ctx = self._context(binding)
            if ctx is _TRANSIENT:
                ctx = self.contexts.get(binding, _TRANSIENT)  # a run proven earlier in this process stays proven
            if ctx is _TRANSIENT:
                with self.lock:  # restore ahead of entries deferred meanwhile, still within PENDING_MAX
                    self.carried[binding] = self.carried.get(binding, 0) + carried
                    newer = self.pending.pop(binding, None)
                    self._defer_locked(binding, [*_entries(events), *_entries(newer)])
                continue
            if ctx is None:  # the board does not prove this run: nothing is attributable to it
                continue
            lineage = self._lineage(binding)
            lost = carried + (0 if events is None else events.lost(lineage, ctx)) + lineage.take_overflow()
            if lost:
                self._record(binding, ctx, [], lost)

    def flush(self, timeout: float = FLUSH_TIMEOUT_S) -> None:
        """Stop accepting, then wait at most ``timeout`` for the writer to drain the queue."""
        with self.lock:
            self.stopping = True
            thread = self.thread
        if thread is not None:
            thread.join(timeout)


def _entries(pending: Optional[PendingLoss]) -> list[tuple[LostEvent, int]]:
    return [] if pending is None else list(pending.counts.items())


def _board_attribution(binding: WorkerBinding) -> Any:
    return query_run_attribution(resolve_kanban_db_path(binding.board), binding.task_id, binding.run_id)


OBSERVER = Observer()

_PARSERS: dict[str, Callable[[Any], Optional[Payload]]] = {
    "pre_llm_call": turn_marker,
    "post_compaction": rotation,
    "post_api_request": call_or_lost,
}


class ObservationHooks:
    """The observer callbacks (``pre_llm_call``, ``post_compaction``, ``post_api_request``) of one plugin context;
    inert until all three are registered (`activate`)."""

    def __init__(self, ctx: Any, observer: Optional[Observer] = None) -> None:
        self.ctx, self.observer, self.active = ctx, observer, False

    def activate(self) -> None:
        self.active = True

    def callback(self, hook: str) -> Callable[..., None]:
        parse = _PARSERS[hook]

        def _observe(**kwargs: Any) -> None:
            try:
                if not self.active:
                    return None
                binding = worker_binding(os.environ, ctx_profile_name(self.ctx), resolve_env_workstream())
                if binding is None:
                    return None
                payload = parse(kwargs)
                if payload is not None:
                    (self.observer or OBSERVER).offer((binding, payload))
            except Exception:  # never fail, delay or redirect the model loop
                pass
            return None

        _observe.__name__ = f"factonio_observe_{hook}"
        return _observe

