"""Bounded `factonio_summary` LLM drainer and the synchronous Watchdog alert helper (I/O shell).

`kick_drainer` starts at most one in-process daemon drain thread; each round leases up to `BATCH_LIMIT`
due `pending` rows and summarizes them on `MAX_WORKERS` threads with a `CALL_TIMEOUT_S` per-call bound.
Live model calls are capped by `InFlightSlots` held until the call thread itself exits, so a call that
outlives its timeout keeps its slot: later rows are handed back to `pending` (no attempt counted) and
no replacement call starts until it finishes.
`summarize_watchdog_alert_sync` makes one bounded (<= `WATCHDOG_TIMEOUT_S`) call at alert emission,
reusing and writing back cached `ready` rows. Both stay silent (zero calls, zero DB writes) while the
opt-in `summary` slot is unset. Seams (`resolve_explicit_summary_model`, `call_summary_llm`,
`summaries_db_path`) are looked up through the `summaries` facade at call time.
"""

from __future__ import annotations

import json
import logging
import math
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Mapping, Optional

from ..config.config import resolve_explicit_summary_model as resolve_explicit_summary_model
from ..foundation.host_bindings import (
    get_plugin_host as get_plugin_host, get_plugin_llm as get_plugin_llm, set_plugin_host as set_plugin_host,
    set_plugin_llm as set_plugin_llm,
)
from ..foundation.validators import valid_session
from . import core, store

logger = logging.getLogger(__name__)

SUMMARY_TASK = "factonio_summary"
MAX_WORKERS = 2
BATCH_LIMIT = 8
CALL_TIMEOUT_S = 15.0
WATCHDOG_TIMEOUT_S = 10.0
MAX_TOKENS = 300
MAX_DRAIN_ROUNDS = 4

# ``call_fn(model_info, messages, timeout_s) -> response text``.
CallFn = Callable[[Mapping[str, Any], list[dict[str, str]], float], Any]

class SlotsExhausted(RuntimeError):
    """Every in-flight call slot is held by a still-running model call."""


class InFlightSlots:
    """Counter of live model-call threads, capped at ``capacity``."""

    def __init__(self, capacity: int) -> None:
        self.capacity = capacity
        self._live = 0
        self._lock = threading.Lock()

    @property
    def live(self) -> int:
        with self._lock:
            return self._live

    def available(self) -> int:
        with self._lock:
            return self.capacity - self._live

    def try_acquire(self) -> bool:
        with self._lock:
            if self._live >= self.capacity:
                return False
            self._live += 1
            return True

    def release(self) -> None:
        with self._lock:
            if self._live <= 0:
                raise RuntimeError("in-flight slot released more times than acquired")
            self._live -= 1


# Separate pools so a drainer backlog never starves synchronous Watchdog alert summaries.
DRAIN_SLOTS = InFlightSlots(MAX_WORKERS)
ALERT_SLOTS = InFlightSlots(MAX_WORKERS)

_KICK_LOCK = threading.Lock()
_DRAINER: dict[str, Optional[threading.Thread]] = {"thread": None}


def facade() -> ModuleType:
    return sys.modules[__name__.rpartition(".")[0]]


class PluginLlmUnavailable(RuntimeError):
    """No host ``ctx.llm`` is bound in this process (``register(ctx)`` never ran here)."""


def inject_session_notice(key_of: Callable[[], Optional[str]], notice: Callable[[], str | tuple[str, dict[str, Any]]]) -> bool:
    """Ask the bound host once to queue ``notice()`` as a user message in session ``key_of()`` (its public keyed
    ``inject_message``); ``True`` only on its literal acceptance. A missing host, seam or target, a refusal or any
    exception is ``False``, never retried."""
    inject = getattr(get_plugin_host(), "inject_message", None)
    if not callable(inject):
        return False
    try:
        key = key_of()
        if key is None or not valid_session(key):
            return False
        from .outside import local_view, outgoing

        if local_view({"session": key}) != {"session": key}:  # the chat is one of this machine's Hermes: nothing leaves with its name
            return False
        message = notice()
        if isinstance(message, tuple):
            prefix, fields = outgoing(list(message))
            text = prefix + json.dumps(fields, ensure_ascii=False)
        else:
            text = outgoing(message)
        return inject(text, role="user", session_key=key) is True
    except Exception:  # an unreadable target, an absent Hermes seam or a host failure: the caller reports it undelivered
        return False


def plugin_llm_complete(llm: Any, model_info: Mapping[str, Any], messages: list[dict[str, str]], *, task: str,
                        max_tokens: int, timeout_s: float, purpose: str) -> str:
    """One ``llm.complete`` call on ``task``'s auxiliary slot; returns the response text.

    Only a per-repository (``repo:``) model forwards ``provider`` / ``model`` overrides, which Hermes gates
    behind ``plugins.entries.factonio.llm.allow_*_override`` (``PluginLlmTrustError`` when denied); an
    ``auxiliary.`` slot is already applied by Hermes through ``task``. Raises ``PluginLlmUnavailable``
    without ``llm``; every error propagates so callers fall back deterministically.
    """
    if llm is None:
        raise PluginLlmUnavailable("ctx.llm is not available in this process")
    overrides: dict[str, str] = {}
    if str(model_info.get("source") or "").startswith("repo:"):
        overrides = {k: str(model_info[k]) for k in ("provider", "model") if model_info.get(k)}
    from .outside import require_public
    require_public(task=task, purpose=purpose, **overrides)
    result = llm.complete(messages, task=task, max_tokens=max_tokens, timeout=timeout_s, purpose=purpose,
                          **overrides)
    return str(getattr(result, "text", "") or "")


def call_summary_llm(model_info: Mapping[str, Any], messages: list[dict[str, str]], timeout_s: float) -> Any:
    """One `factonio_summary` call through the bound ``ctx.llm``; returns the response text."""
    return plugin_llm_complete(get_plugin_llm(), model_info, messages, task=SUMMARY_TASK, max_tokens=MAX_TOKENS,
                               timeout_s=timeout_s, purpose=SUMMARY_TASK)


def bounded_timeout(timeout_s: Any, cap: float) -> float:
    """``timeout_s`` clamped to ``[0.1, cap]``; non-numeric or non-finite values use ``cap``."""
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not math.isfinite(timeout_s):
        return cap
    return min(cap, max(0.1, float(timeout_s)))


def call_with_timeout(fn: Callable[[], Any], timeout_s: float, slots: InFlightSlots) -> Any:
    """Run ``fn`` in a daemon thread holding one of ``slots`` until ``fn`` returns.

    ``SlotsExhausted`` (no thread started) when every slot is held; ``TimeoutError`` if ``fn`` does not finish
    within ``timeout_s`` (its slot stays held until it actually exits).
    """
    if not slots.try_acquire():
        raise SlotsExhausted(f"all {slots.capacity} summary call slots are busy")
    box: dict[str, Any] = {}

    def _target() -> None:
        try:
            box["value"] = fn()
        except Exception as exc:
            box["error"] = exc
        finally:
            slots.release()

    worker = threading.Thread(target=_target, name="factonio-summary-call", daemon=True)
    try:
        worker.start()
    except BaseException:
        slots.release()
        raise
    worker.join(timeout_s)
    if worker.is_alive():
        raise TimeoutError(f"summary call exceeded {timeout_s:.1f}s")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _generate(kind: str, prepared: Mapping[str, Any], model_info: Mapping[str, Any], call_fn: CallFn,
              timeout_s: float, slots: InFlightSlots) -> Optional[dict[str, str]]:
    """Validated payload from one bounded model call; raises on call errors, ``None`` on invalid output."""
    from .outside import local_view, outgoing

    def generate() -> Any:
        public = outgoing(dict(prepared))
        messages = core.build_summary_messages(core.bounded_input(public))
        return call_fn(model_info, messages, timeout_s)

    text = call_with_timeout(generate, timeout_s, slots)
    payload = core.parse_summary_output(kind, text)
    return local_view(payload) if payload else None


def _model_for(repo_slug: str, cache: dict[str, Optional[dict[str, Any]]]) -> Optional[dict[str, Any]]:
    if repo_slug not in cache:
        cache[repo_slug] = facade().resolve_explicit_summary_model(repo_slug or None)
    return cache[repo_slug]


def _summarize_row(row: Mapping[str, Any], model_info: Mapping[str, Any], call_fn: CallFn, timeout_s: float,
                   now: Optional[float], db_path: Optional[Path]) -> str:
    """Summarize one leased row and record the outcome.

    Returns ``ready``, ``pending`` (retry), ``failed``, or ``deferred`` (no free call slot, or no ``ctx.llm``
    bound in this process: lease released, no attempt counted).
    """
    key = (row["kind"], row["entity_key"], row["input_digest"])
    try:
        payload = _generate(row["kind"], row["input"], model_info, call_fn, timeout_s, DRAIN_SLOTS)
        error: Any = "invalid summary output"
    except (SlotsExhausted, PluginLlmUnavailable):
        store.release_claim(*key, db_path=db_path)
        return "deferred"
    except Exception as exc:
        payload, error = None, type(exc).__name__
    if payload is not None and store.mark_ready(*key, payload, now=now, db_path=db_path):
        return "ready"
    return store.mark_retry_or_failed(*key, error, now=now, db_path=db_path) or "skipped"


def drain_pending_once(*, call_fn: Optional[CallFn] = None, batch_limit: int = BATCH_LIMIT,
                       max_workers: int = MAX_WORKERS, timeout_s: float = CALL_TIMEOUT_S,
                       now: Optional[float] = None, db_path: Optional[Path] = None) -> dict[str, int]:
    """Lease and summarize one batch of due rows; returns outcome counts (``claimed`` plus per-status).

    Claims nothing while every `DRAIN_SLOTS` slot is held by a live call. Rows whose repo has no explicit
    `summary` model are left untouched (their lease simply expires); rows that find no free slot are
    ``deferred`` back to `pending` without counting an attempt.
    """
    counts = {"claimed": 0, "ready": 0, "pending": 0, "failed": 0, "skipped": 0, "deferred": 0}
    if DRAIN_SLOTS.available() <= 0:
        return counts
    rows = store.claim_due_pending(limit=batch_limit, now=now, db_path=db_path)
    counts["claimed"] = len(rows)
    cache: dict[str, Optional[dict[str, Any]]] = {}
    jobs = [(row, _model_for(str(row.get("repo_slug") or ""), cache)) for row in rows]
    runnable = [(row, model) for row, model in jobs if model is not None]
    counts["skipped"] += len(jobs) - len(runnable)
    if not runnable:
        return counts
    fn = call_fn or facade().call_summary_llm
    bound = bounded_timeout(timeout_s, CALL_TIMEOUT_S)
    with ThreadPoolExecutor(max_workers=max(1, min(MAX_WORKERS, int(max_workers)))) as pool:
        outcomes = list(pool.map(lambda job: _summarize_row(job[0], job[1], fn, bound, now, db_path), runnable))
    for outcome in outcomes:
        counts[outcome] = counts.get(outcome, 0) + 1
    return counts


def _drain_loop(call_fn: Optional[CallFn], db_path: Optional[Path]) -> None:
    try:
        for _ in range(MAX_DRAIN_ROUNDS):
            counts = drain_pending_once(call_fn=call_fn, db_path=db_path)
            if counts["ready"] + counts["pending"] + counts["failed"] == 0:
                return
    except Exception as exc:
        logger.debug("factonio summary drainer stopped: %s", type(exc).__name__)


def kick_drainer(*, call_fn: Optional[CallFn] = None, db_path: Optional[Path] = None) -> Optional[threading.Thread]:
    """Start the background drainer unless one is running or `summaries.db` does not exist (non-blocking).

    Returns the started thread (tests may ``join`` it), else ``None``.
    """
    try:
        if not store.resolve_db_path(db_path).is_file():
            return None
    except OSError:
        return None
    with _KICK_LOCK:
        running = _DRAINER["thread"]
        if running is not None and running.is_alive():
            return None
        thread = threading.Thread(target=_drain_loop, args=(call_fn, db_path), name="factonio-summary-drainer",
                                  daemon=True)
        _DRAINER["thread"] = thread
        thread.start()
    return thread


def kick_drainer_if_pending(*, db_path: Optional[Path] = None) -> Optional[threading.Thread]:
    """Read-only due-row probe, then `kick_drainer` (never creates `summaries.db`)."""
    return kick_drainer(db_path=db_path) if store.has_due_pending(db_path=db_path) else None


def enqueue_if_enabled(kind: str, entity_key: str, fields: Mapping[str, Any], *, repo_slug: Optional[str] = None,
                       kick: bool = True, db_path: Optional[Path] = None) -> Optional[str]:
    """Enqueue (and kick the drainer) only when the opt-in `summary` model is explicitly configured.

    Returns the input digest, or ``None`` when the slot is off or the store is unwritable.
    """
    if facade().resolve_explicit_summary_model(repo_slug) is None:
        return None
    digest = store.enqueue_summary(kind, entity_key, fields, repo_slug=repo_slug, db_path=db_path)
    if digest is not None and kick:
        kick_drainer(db_path=db_path)
    return digest


def enqueue_best_effort(kind: str, entity_key: Any, fields: Mapping[str, Any], *, repo_slug: Optional[str] = None,
                        kick: bool = True) -> Optional[str]:
    """`enqueue_if_enabled` for lifecycle trigger sites: never raises, so a summary can never break a tool,
    hook or gate. Returns the digest, or ``None`` when off, invalid (e.g. a blank ``entity_key``) or unwritable.
    """
    try:
        return facade().enqueue_if_enabled(kind, entity_key, fields, repo_slug=repo_slug or None, kick=kick)
    except Exception as exc:
        logger.debug("factonio summary enqueue skipped: %s", type(exc).__name__)
        return None


def _cached_alert(entity_key: str, digest: str, db_path: Optional[Path]) -> tuple[bool, Optional[dict[str, str]]]:
    """``(final, payload)``: a `ready` row's payload or a `failed` row's permanent fallback end the lookup."""
    found = store.lookup_digest("watchdog_alert", entity_key, digest, db_path=db_path)
    if found is None or found["status"] == "pending":
        return False, None
    return True, found["payload"]


def summarize_watchdog_alert_sync(entity_key: str, fields: Mapping[str, Any], *, repo_slug: Optional[str] = None,
                                  timeout_s: float = WATCHDOG_TIMEOUT_S, call_fn: Optional[CallFn] = None,
                                  db_path: Optional[Path] = None) -> Optional[dict[str, str]]:
    """``{"headline", "detail"}`` for a Watchdog alert within ``timeout_s`` (<= 10s), else ``None``.

    ``None`` (deterministic fallback) when the slot is unset, the inputs are invalid, every `ALERT_SLOTS` slot
    is held by a still-running call, the call errors or times out, or the output fails validation. A cached `ready` row for the same digest is reused without a call;
    a fresh valid result is cached back best-effort.
    """
    model_info = facade().resolve_explicit_summary_model(repo_slug)
    if model_info is None:
        return None
    try:
        try:
            prepared, digest = store.prepared_key("watchdog_alert", entity_key, fields)
        except OSError:
            # With no usable key there is no cache lookup or write. The model still gets only public fields.
            prepared = core.prepare_summary_input("watchdog_alert", fields, bounded=False)
            return _generate("watchdog_alert", prepared, model_info, call_fn or facade().call_summary_llm,
                             bounded_timeout(timeout_s, WATCHDOG_TIMEOUT_S), ALERT_SLOTS)
        final, cached = _cached_alert(entity_key, digest, db_path)
        if final:
            return cached
        bound = bounded_timeout(timeout_s, WATCHDOG_TIMEOUT_S)
        payload = _generate("watchdog_alert", prepared, model_info, call_fn or facade().call_summary_llm, bound,
                            ALERT_SLOTS)
    except Exception as exc:
        logger.debug("watchdog alert summary skipped: %s", type(exc).__name__)
        return None
    if payload is not None:
        try:
            store.put_ready_sync("watchdog_alert", entity_key, fields, payload, repo_slug=repo_slug, db_path=db_path)
        except Exception as exc:
            logger.debug("watchdog alert summary not cached: %s", type(exc).__name__)
    return payload
