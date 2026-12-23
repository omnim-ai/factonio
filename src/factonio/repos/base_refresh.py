"""Bounded, coalesced background refresh of the remote base observations behind `/v2` Publish availability.

`kick_base_refresh` never blocks on a remote: it queues each due target once (however many callers name it) and starts
at most `MAX_WORKERS` daemon threads, which drain the whole queue oldest observation first, so a stalled remote holds
one worker for at most `LOOKUP_TIMEOUT_S` and never starves the others for good.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Iterable, Mapping

from ..config.config import get_repo
from ..trail import base_key, read_remote_bases, record_remote_base
from ..verification.publish_remote import UNKNOWN, is_due
from .forge import entry_checkout
from .publish_remote import base_target, check_base

logger = logging.getLogger(__name__)

MAX_WORKERS = 2
QUEUE_LIMIT = 256

_LOCK = threading.Lock()
_QUEUE: dict[str, Mapping[str, Any]] = {}
_ACTIVE: set[str] = set()
_WORKERS: list[threading.Thread] = []


def _refresh(target: Mapping[str, Any]) -> None:
    started_ms = int(time.time() * 1000)
    entry = get_repo(target["repo"])
    if entry is None or base_target(entry, target["remote"], target["base"]) != dict(target):
        return  # registered differently since: the next read names the current target
    cwd = entry_checkout(entry)
    if cwd is None:
        record_remote_base(target, UNKNOWN, started_ms)
    else:
        check_base(entry, cwd, target["remote"], target["base"])


def _drain() -> None:
    while True:
        with _LOCK:
            if not _QUEUE:
                _WORKERS.remove(threading.current_thread())
                return
            key = next(iter(_QUEUE))
            target = _QUEUE.pop(key)
            _ACTIVE.add(key)
        try:
            _refresh(target)
        except Exception as exc:  # one target never stops the drain
            logger.debug("factonio base refresh failed: %s", exc)
        finally:
            with _LOCK:
                _ACTIVE.discard(key)


def kick_base_refresh(targets: Iterable[Mapping[str, Any]]) -> list[threading.Thread]:
    """Queue every due target not already queued or running; the worker threads now running (empty: nothing to do)."""
    seen, now_ms = read_remote_bases(), int(time.time() * 1000)
    due = {key: t for t in targets if is_due(seen.get(key := base_key(t)), now_ms)}
    with _LOCK:
        for key in sorted(due, key=lambda k: seen[k]["started_ms"] if k in seen else 0):
            if key not in _ACTIVE and len(_QUEUE) < QUEUE_LIMIT:
                _QUEUE.setdefault(key, due[key])
        for _ in range(min(MAX_WORKERS - len(_WORKERS), len(_QUEUE))):
            thread = threading.Thread(target=_drain, name="factonio-base-refresher", daemon=True)
            _WORKERS.append(thread)
            try:
                thread.start()
            except RuntimeError:  # no thread available: the queue waits for the next kick
                _WORKERS.remove(thread)
                break
        return list(_WORKERS)
