"""Best-effort model-call observer for ``factonio`` Kanban workers (never a tool, prompt, exporter or gate).

Three public Hermes hooks feed it: ``pre_llm_call`` (a turn started in a session), ``post_compaction`` (a committed
compaction rotated the session) and ``post_api_request`` (a completed model request). Each callback does no I/O and
never waits: it rejects non-worker contexts (`observation.worker_binding`) before copying anything, whitelists scalars
(`observation.call_fact` / `turn_marker` / `rotation`) and returns ``None`` (no injected context, directive or changed
result). Markers are applied at once to the binding's in-memory `observation.MainLineage` (never queued, so never
lost); calls are offered to a fixed-size queue with ``put_nowait``. `ObservationHooks` stays inert until all three
hooks are registered (`factonio._register_worker_observation`): a host missing one never observes, rather than
miscounting.

One daemon writer thread per process (started on demand, exiting when idle) drains bounded batches in order. It proves
the run against the read-only board (`store_kanban.query_run_attribution`), which admits the lineage's root, and
stores primary-loop calls in `observations.db` (`observation_store.record_calls`). Nothing is retried and no
measurement is invented. A call that cannot be stored is classified with its identity intact and only the run's own
primary calls (`observation.loss_applies`) enter that run's bounded `observation.LossLedger`, keyed by the proven run
(never by the binding, so a replaced board's new run never inherits another run's loss):

- a full queue: classified at once against the proven run; child and fork calls are dropped as unrelated;
- an unreadable board: classified with the last proven run, else kept as a candidate (its turn has a marker) until
  the board proves the run;
- a failed store write: its calls are kept for the next write against the same run (on idle polls and before the
  writer exits, so a final batch needs no later traffic).

Only proven primary calls become ``lost`` (once per request id, never beside a stored copy). Evidence past a bound,
without a request id, or whose turn marker did not fit (`MainLineage.take_overflow`) is ``unclassified``: incomplete
coverage, never a primary-loss count. An ``atexit`` flush bounded by `FLUSH_TIMEOUT_S` keeps a short-lived worker's
final calls.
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
    LossLedger,
    LostEvent,
    MainLineage,
    Marker,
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
    """The process-wide bounded queue, its single on-demand writer thread and the per-run loss bookkeeping."""

    def __init__(self, *, write: Callable[..., Any] = record_calls,
                 attribution: Optional[Callable[[WorkerBinding], Any]] = None,
                 clock: Callable[[], float] = time.time, idle_exit_s: float = IDLE_EXIT_S) -> None:
        self.queue: queue.Queue[Item] = queue.Queue(QUEUE_MAX)
        self.lock = threading.Lock()
        # Guarded by ``lock`` (hooks and the writer both use them; nothing under it does I/O).
        self.lineages: dict[WorkerBinding, MainLineage] = {}
        self.contexts: dict[WorkerBinding, RunContext] = {}
        self.pending: dict[WorkerBinding, LossLedger] = {}  # lost before the run was proven: candidates only
        self.owed: dict[str, tuple[RunContext, LossLedger]] = {}  # the proven run's own loss, by run key
        self.thread: Optional[threading.Thread] = None
        self.stopping = False
        self.write, self.clock, self.idle_exit_s = write, clock, idle_exit_s
        self.attribution = attribution or _board_attribution
        self.exit_registered = False

    # --- hook side (no I/O, never blocks) ---

    def offer(self, item: Item) -> None:
        binding, payload = item
        with self.lock:
            if isinstance(payload, (TurnMarker, Rotation)):
                self._lineage_locked(binding).note(payload)
                return
            try:
                self.queue.put_nowait(item)
            except queue.Full:
                self._lose_locked(binding, as_lost(payload))
            self._ensure_writer()

    def _lineage_locked(self, binding: WorkerBinding) -> MainLineage:
        return self.lineages.setdefault(binding, MainLineage())

    def _ledger_locked(self, ctx: RunContext) -> LossLedger:
        return self.owed.setdefault(ctx.key, (ctx, LossLedger(PENDING_MAX)))[1]

    def _lose_locked(self, binding: WorkerBinding, event: LostEvent) -> None:
        """Classify an unstored call: the proven run's own primary call is owed loss; before proof a call whose turn
        has a marker stays a candidate; anything else is unrelated and dropped."""
        lineage, ctx = self._lineage_locked(binding), self.contexts.get(binding)
        if ctx is not None:
            if loss_applies(lineage, ctx, event):
                self._ledger_locked(ctx).add(event)
        elif lineage.maybe_main(event.turn_id):
            self.pending.setdefault(binding, LossLedger(PENDING_MAX)).add(event)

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
            # Idle (and before exiting): retry pending and owed loss without waiting for later traffic.
            self._safe(self._settle)
            if self._should_exit(idle_since):
                return

    def _safe(self, step: Callable[..., None], *args: Any) -> None:
        try:
            step(*args)
        except Exception:  # an observer bug must never kill the writer or reach the agent loop
            logger.debug("factonio observation batch skipped")

    def drain(self, batch: list[Item]) -> None:
        """Write each binding's primary calls once per batch, then settle pending and owed loss."""
        groups: dict[WorkerBinding, list[Payload]] = {}
        for binding, payload in batch:
            groups.setdefault(binding, []).append(payload)
        for binding, payloads in groups.items():
            self._write_group(binding, payloads)
        self._settle()

    def _context(self, binding: WorkerBinding) -> Any:
        """The proven `RunContext`, ``None`` when the board disproves the run, or `_TRANSIENT` when it is unreadable."""
        try:
            task, run, event, generation = self.attribution(binding)
        except Exception:  # missing, locked, damaged or replaced board
            return _TRANSIENT
        admission = admission_record(binding.board, binding.task_id, binding.run_id, event)
        ctx = run_context(binding, task, run, admission, generation)
        with self.lock:
            if ctx is None or admission is None:
                # A run proven earlier in this process that the board stops proving (rows changed mid-run): its
                # later evidence is classified against the proven run, never silently dropped.
                return _TRANSIENT if binding in self.contexts else None
            self._lineage_locked(binding).admit(admission.session_id)
            self.contexts[binding] = ctx
        return ctx

    def _write_group(self, binding: WorkerBinding, payloads: list[Payload]) -> None:
        with self.lock:  # markers handed to `drain` directly (the hooks apply theirs in `offer`)
            lineage = self._lineage_locked(binding)
            for p in payloads:
                if isinstance(p, (TurnMarker, Rotation)):
                    lineage.note(p)
        events = [p for p in payloads if isinstance(p, (CallFact, LostEvent))]
        if not events:
            return
        ctx = self._context(binding)
        if ctx is _TRANSIENT:
            with self.lock:
                for p in events:
                    self._lose_locked(binding, as_lost(p))
            return
        if ctx is None:
            return
        own = LossLedger(PENDING_MAX)
        with self.lock:
            facts = [p for p in events if isinstance(p, CallFact) and lineage.is_main(p.session_id, p.turn_id)
                     and call_in_run(ctx, p)]
            for p in events:
                if isinstance(p, LostEvent) and loss_applies(lineage, ctx, p):
                    own.add(p)
        if facts or own:  # a call outside its run or of another agent is not evidence: nothing to store
            self._record(ctx, facts, own)

    def _record(self, ctx: RunContext, facts: list[CallFact], own: LossLedger) -> None:
        try:
            now = self.clock()
            self.write(ctx, facts, now=now, lost=own.counted(), unclassified=own.uncertain(now))
        except Exception:  # locked, damaged or unwritable store: keep the loss for this run, never retry the calls
            with self.lock:
                ledger = self._ledger_locked(ctx)
                for fact in facts:
                    ledger.add(as_lost(fact))
                ledger.merge(own)

    def _settle(self) -> None:
        """Classify pending candidates once the board proves their run (an unreadable board keeps them, a board that
        disproves it drops them), then write each proven run's owed loss against that run."""
        with self.lock:
            waiting = list(self.pending)
        for binding in waiting:
            ctx = self._context(binding)
            with self.lock:
                proven = self.contexts.get(binding) if ctx is _TRANSIENT else ctx
                if ctx is None:
                    self.pending.pop(binding, None)  # the board does not prove this run: nothing is attributable
                if isinstance(proven, RunContext) and binding in self.pending:
                    own = self.pending.pop(binding).classify(self._lineage_locked(binding), proven)
                    self._ledger_locked(proven).merge(own)
        with self.lock:
            for binding, ctx in self.contexts.items():
                overflow = self._lineage_locked(binding).take_overflow()
                if overflow:
                    self._ledger_locked(ctx).unclassified += overflow
            due, self.owed = self.owed, {}
        for ctx, ledger in due.values():
            if ledger:
                self._record(ctx, [], ledger)

    def flush(self, timeout: float = FLUSH_TIMEOUT_S) -> None:
        """Stop accepting, then wait at most ``timeout`` for the writer to drain the queue."""
        with self.lock:
            self.stopping = True
            thread = self.thread
        if thread is not None:
            thread.join(timeout)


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
