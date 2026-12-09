"""Bounded, thread-safe, process-local memo for `/v2` projections, keyed by a store watermark version (no disk I/O)."""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Hashable
from typing import Any, Callable, TypeVar

MAX_ENTRIES = 512
_T = TypeVar("_T")
_LOCK = threading.Lock()
_ENTRIES: OrderedDict[Hashable, tuple[Hashable, Any]] = OrderedDict()


def get_or_compute(key: Hashable, version: Hashable, fn: Callable[[], _T]) -> _T:
    """The value memoized for ``key`` at ``version``, else ``fn()`` stored as the newest entry (least recently used
    entries beyond `MAX_ENTRIES` are evicted). ``fn`` runs outside the lock; an exception stores nothing."""
    with _LOCK:
        hit = _ENTRIES.get(key)
        if hit is not None and hit[0] == version:
            _ENTRIES.move_to_end(key)
            value: _T = hit[1]
            return value
    value = fn()
    with _LOCK:
        _ENTRIES[key] = (version, value)
        _ENTRIES.move_to_end(key)
        while len(_ENTRIES) > MAX_ENTRIES:
            _ENTRIES.popitem(last=False)
    return value


def peek(key: Hashable, version: Hashable) -> tuple[bool, Any]:
    """``(True, value)`` when ``key`` is memoized at exactly ``version`` (marked most recently used), else
    ``(False, None)``; lets a caller batch-compute only its misses before `get_or_compute` stores them."""
    with _LOCK:
        hit = _ENTRIES.get(key)
        if hit is None or hit[0] != version:
            return False, None
        _ENTRIES.move_to_end(key)
        return True, hit[1]


def clear() -> None:
    with _LOCK:
        _ENTRIES.clear()


def size() -> int:
    with _LOCK:
        return len(_ENTRIES)
