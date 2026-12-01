"""Bounded `factonio_summary` LLM drainer and the synchronous Watchdog alert helper (I/O shell).

`kick_drainer` starts at most one in-process daemon drain thread; each round leases up to `BATCH_LIMIT`
due `pending` rows and summarizes them on `MAX_WORKERS` threads with a `CALL_TIMEOUT_S` per-call bound.
`summarize_watchdog_alert_sync` makes one bounded (<= `WATCHDOG_TIMEOUT_S`) call at alert emission,
reusing and writing back cached `ready` rows. Both stay silent (zero calls, zero DB writes) while the
opt-in `summary` slot is unset. Seams (`resolve_explicit_summary_model`, `call_summary_llm`,
`summaries_db_path`) are looked up through the `summaries` facade at call time.
"""

from __future__ import annotations

import logging
import math
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Mapping, Optional

from ..config import resolve_explicit_summary_model as resolve_explicit_summary_model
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

_KICK_LOCK = threading.Lock()
_DRAINER: dict[str, Optional[threading.Thread]] = {"thread": None}


def facade() -> ModuleType:
    return sys.modules[__name__.rpartition(".")[0]]


def call_summary_llm(model_info: Mapping[str, Any], messages: list[dict[str, str]], timeout_s: float) -> Any:
    """One `factonio_summary` auxiliary call; returns the response text."""
    from agent.auxiliary_client import call_llm, extract_content_or_reasoning

    response = call_llm(
        task=SUMMARY_TASK,
        provider=model_info.get("provider") or None,
        model=model_info.get("model") or None,
        messages=messages,
        max_tokens=MAX_TOKENS,
        timeout=timeout_s,
    )
    return extract_content_or_reasoning(response)


def bounded_timeout(timeout_s: Any, cap: float) -> float:
    """``timeout_s`` clamped to ``[0.1, cap]``; non-numeric or non-finite values use ``cap``."""
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not math.isfinite(timeout_s):
        return cap
    return min(cap, max(0.1, float(timeout_s)))


def call_with_timeout(fn: Callable[[], Any], timeout_s: float) -> Any:
    """Run ``fn`` in a daemon thread; ``TimeoutError`` if it does not finish within ``timeout_s``."""
    box: dict[str, Any] = {}

    def _target() -> None:
        try:
            box["value"] = fn()
        except Exception as exc:
            box["error"] = exc

    worker = threading.Thread(target=_target, name="factonio-summary-call", daemon=True)
    worker.start()
    worker.join(timeout_s)
    if worker.is_alive():
        raise TimeoutError(f"summary call exceeded {timeout_s:.1f}s")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _generate(kind: str, prepared: Mapping[str, Any], model_info: Mapping[str, Any], call_fn: CallFn,
              timeout_s: float) -> Optional[dict[str, str]]:
    """Validated payload from one bounded model call; raises on call errors, ``None`` on invalid output."""
    messages = core.build_summary_messages(prepared)
    text = call_with_timeout(lambda: call_fn(model_info, messages, timeout_s), timeout_s)
    return core.parse_summary_output(kind, text)


def _model_for(repo_slug: str, cache: dict[str, Optional[dict[str, Any]]]) -> Optional[dict[str, Any]]:
    if repo_slug not in cache:
        cache[repo_slug] = facade().resolve_explicit_summary_model(repo_slug or None)
    return cache[repo_slug]


def _summarize_row(row: Mapping[str, Any], model_info: Mapping[str, Any], call_fn: CallFn, timeout_s: float,
                   now: Optional[float], db_path: Optional[Path]) -> str:
    """Summarize one leased row and record the outcome; returns ``ready``, ``pending`` (retry) or ``failed``."""
    key = (row["kind"], row["entity_key"], row["input_digest"])
    try:
        payload = _generate(row["kind"], row["input"], model_info, call_fn, timeout_s)
        error: Any = "invalid summary output"
    except Exception as exc:
        payload, error = None, f"{type(exc).__name__}: {exc}"
    if payload is not None and store.mark_ready(*key, payload, now=now, db_path=db_path):
        return "ready"
    return store.mark_retry_or_failed(*key, error, now=now, db_path=db_path) or "skipped"


def drain_pending_once(*, call_fn: Optional[CallFn] = None, batch_limit: int = BATCH_LIMIT,
                       max_workers: int = MAX_WORKERS, timeout_s: float = CALL_TIMEOUT_S,
                       now: Optional[float] = None, db_path: Optional[Path] = None) -> dict[str, int]:
    """Lease and summarize one batch of due rows; returns outcome counts (``claimed`` plus per-status).

    Rows whose repo has no explicit `summary` model are left untouched (their lease simply expires).
    """
    rows = store.claim_due_pending(limit=batch_limit, now=now, db_path=db_path)
    counts = {"claimed": len(rows), "ready": 0, "pending": 0, "failed": 0, "skipped": 0}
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
            if counts["claimed"] == 0 or counts["claimed"] == counts["skipped"]:
                return
    except Exception as exc:
        logger.debug("factonio summary drainer stopped: %s", exc)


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

    ``None`` (deterministic fallback) when the slot is unset, the inputs are invalid, the call errors or times
    out, or the output fails validation. A cached `ready` row for the same digest is reused without a call;
    a fresh valid result is cached back best-effort.
    """
    model_info = facade().resolve_explicit_summary_model(repo_slug)
    if model_info is None:
        return None
    try:
        prepared, digest = store.prepared_key("watchdog_alert", entity_key, fields)
        final, cached = _cached_alert(entity_key, digest, db_path)
        if final:
            return cached
        bound = bounded_timeout(timeout_s, WATCHDOG_TIMEOUT_S)
        payload = _generate("watchdog_alert", prepared, model_info, call_fn or facade().call_summary_llm, bound)
    except Exception as exc:
        logger.debug("watchdog alert summary skipped: %s", exc)
        return None
    if payload is not None:
        try:
            store.put_ready_sync("watchdog_alert", entity_key, fields, payload, repo_slug=repo_slug, db_path=db_path)
        except Exception as exc:
            logger.debug("watchdog alert summary not cached: %s", exc)
    return payload
