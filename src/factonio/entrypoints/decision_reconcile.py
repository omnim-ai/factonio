"""When the Decision Request ledger is reconciled (Adapter): the plugin's Kanban transition observers and dispatch
tick; the first tick after a start catches up on work that already waits.

Every trigger runs the same complete, idempotent pass, so a duplicate, late or missed event converges on the next one.
A pass reads the served board's governing records once (`projections.decision_records.read_live`) and hands them
to `runtime.decision_requests.reconcile`; when a record moves meanwhile, each remaining write refuses itself and the
pass starts over. An unreadable store writes nothing: a failed read is never evidence that an obligation is gone.
Workers never run it; the gateway's own observers and next tick do.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from ..config.config import in_worker_context
from ..foundation.store_kanban import resolve_kanban_db_path
from ..projections import decision_records as records
from ..runtime import decision_requests

logger = logging.getLogger("factonio.decision_reconcile")
ATTEMPTS = 3
_PASS = threading.Lock()


class _Moved(Exception):
    """A governing record changed after this pass read it."""


def reconcile(load_scope: records.LoadScope) -> int:
    """One pass over the served board: how many rows its last read wrote. `records.StoreUnavailableError` /
    `decision_requests.RequestRefused` when a store cannot be read; when the records moved `ATTEMPTS` times, the rest
    is left to the next trigger (``0``)."""
    for _ in range(ATTEMPTS):
        reading = records.read_live(load_scope)
        if not resolve_kanban_db_path().exists():
            raise records.StoreUnavailableError("The board is missing, so no obligation can be established.")

        def current(mark: records.Mark = reading.mark) -> None:
            if records.read_mark() != mark:
                raise _Moved

        try:
            return decision_requests.reconcile(reading.live(), board=reading.sources.board, current=current,
                                               unknown=reading.unknown())
        except _Moved:
            continue
    return 0


def observer(load_scope: records.LoadScope) -> Callable[..., None]:
    """The callback of every Kanban transition hook and dispatch tick (its returns are ignored by the host). A
    trigger that arrives during a pass waits and runs its own: it may announce what that pass had already read past."""
    def on_transition(**kwargs: Any) -> None:
        if kwargs.get("dry_run") or in_worker_context():
            return
        if resolve_kanban_db_path(kwargs.get("board")) != resolve_kanban_db_path():
            return  # another board: its obligations are not served here
        with _PASS:
            try:
                reconcile(load_scope)
            except (records.StoreUnavailableError, decision_requests.RequestRefused, OSError) as exc:
                logger.warning("factonio decision requests were not reconciled: %s", exc)

    return on_transition
