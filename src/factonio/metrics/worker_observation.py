"""Best-effort `post_api_request` observer for ``factonio`` Kanban workers (never a tool, prompt, exporter or gate).

The hook callback does no I/O and never waits: it rejects non-worker contexts (`observation.worker_binding`) before
copying anything, whitelists the call's scalars (`observation.call_fact`) and offers them to a fixed-size queue with
``put_nowait``. One daemon writer thread per process (started on demand, exiting when idle) drains bounded batches:
it proves each session's attribution against the read-only board (`store_kanban.query_run_attribution`) and stores
attributed calls in `observations.db` (`observation_store.record_calls`). A full queue, a failed write or an invalid
event of the bound session is recorded as loss on the run, never retried; nothing escapes the callback, which always
returns ``None`` (no directive, no changed result). An ``atexit`` flush bounded by `FLUSH_TIMEOUT_S` keeps a
short-lived worker's final calls.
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
    RunContext,
    WorkerBinding,
    call_fact,
    call_in_run,
    lost_event,
    run_context,
    session_admitted,
    worker_binding,
)
from .observation_store import record_calls

logger = logging.getLogger(__name__)

QUEUE_MAX = 256
BATCH_MAX = 64
POLL_S = 0.2
IDLE_EXIT_S = 5.0
FLUSH_TIMEOUT_S = 2.0

# A queued item: a validated call, or the session of an invalid event (counted as loss once attributed).
Payload = Union[CallFact, LostEvent]
Item = tuple[WorkerBinding, Payload]


class Observer:
    """The process-wide bounded queue and its single on-demand writer thread."""

    def __init__(self, *, write: Callable[..., Any] = record_calls,
                 attribution: Optional[Callable[[WorkerBinding], Any]] = None,
                 clock: Callable[[], float] = time.time, idle_exit_s: float = IDLE_EXIT_S) -> None:
        self.queue: queue.Queue[Item] = queue.Queue(QUEUE_MAX)
        self.dropped: dict[WorkerBinding, int] = {}
        self.attributed: set[WorkerBinding] = set()
        self.lock = threading.Lock()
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
                self.dropped[item[0]] = self.dropped.get(item[0], 0) + 1
            self._ensure_writer()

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
                self._safe_drain(batch)
                idle_since = self.clock()
            elif self._should_exit(idle_since):
                return

    def _safe_drain(self, batch: list[Item]) -> None:
        try:
            self.drain(batch)
        except Exception:  # an observer bug must never kill the writer or reach the agent loop
            logger.debug("factonio observation batch skipped")

    def drain(self, batch: list[Item]) -> None:
        """Write each binding's attributed calls once per batch (plus any pending loss)."""
        groups: dict[WorkerBinding, list[Payload]] = {}
        for binding, payload in batch:
            groups.setdefault(binding, []).append(payload)
        for binding, payloads in groups.items():
            self._write_group(binding, payloads)
        self._write_pending_loss()

    def _context(self, binding: WorkerBinding) -> Optional[tuple[RunContext, Optional[str]]]:
        """The bound run and its ``owner_admitted`` payload, or ``None`` when the board does not prove the run."""
        try:
            task, run, admitted = self.attribution(binding)
        except Exception:  # missing, locked or damaged board: nothing is attributable
            return None
        ctx = run_context(binding, task, run)
        return None if ctx is None else (ctx, admitted)

    def _take_dropped(self, binding: WorkerBinding) -> int:
        with self.lock:
            return self.dropped.pop(binding, 0)

    def _write_group(self, binding: WorkerBinding, payloads: list[Payload]) -> None:
        found = self._context(binding)
        if found is None:
            return
        ctx, admitted = found
        mine = [p for p in payloads if session_admitted(binding, admitted, p.session_id, p.turn_id)]
        if mine:
            self.attributed.add(binding)
        facts = [p for p in mine if isinstance(p, CallFact) and call_in_run(ctx, p)]
        lost = sum(isinstance(p, LostEvent) for p in mine) + (self._take_dropped(binding) if mine else 0)
        if facts or lost:  # a call outside its run is not evidence: nothing to store
            self._record(binding, ctx, facts, lost)

    def _record(self, binding: WorkerBinding, ctx: RunContext, facts: list[CallFact], lost: int) -> None:
        try:
            self.write(ctx, facts, now=self.clock(), lost=lost)
        except Exception:  # locked, damaged or unwritable store: count the loss, never retry the calls
            with self.lock:
                self.dropped[binding] = self.dropped.get(binding, 0) + lost + len(facts)

    def _write_pending_loss(self) -> None:
        """Queue-full drops or failed writes with no later call to carry them reach the run once its session has
        been attributed in this process."""
        with self.lock:
            pending = [b for b, n in self.dropped.items() if n and b in self.attributed]
        for binding in pending:
            found = self._context(binding)
            lost = self._take_dropped(binding)
            if found is not None and lost:
                self._record(binding, found[0], [], lost)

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


def make_post_api_request_hook(ctx: Any, observer: Optional[Observer] = None) -> Callable[..., None]:
    """The ``post_api_request`` callback: whitelist, validate and offer; always returns ``None``."""

    def _on_post_api_request(**kwargs: Any) -> None:
        try:
            binding = worker_binding(os.environ, ctx_profile_name(ctx), resolve_env_workstream())
            if binding is None:
                return None
            payload: Optional[Payload] = call_fact(kwargs) or lost_event(kwargs)
            if payload is not None:
                (observer or OBSERVER).offer((binding, payload))
        except Exception:  # never fail, delay or redirect the model loop
            pass
        return None

    return _on_post_api_request

