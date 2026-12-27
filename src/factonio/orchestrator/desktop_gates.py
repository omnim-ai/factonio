"""The owner's Plan and Promise decisions confirmed in Desktop (Domain Operations), through the host-authenticated API that
also takes Retry-limit decisions and Land (`merge_only.record_desktop_limit_choice` is the Merge-only one).

A plan choice is bound to every pin the owner reviewed (`verification.plan_pins`) and written by the CLI's own locked
operation (`plan_choice.commit_choice`), so either surface sees, repeats and delivers the other's. A promise approval is
written by `retry_limit.record_promise_approval`, as for the CLI, and also bound to the exact wait it was shown on
(`verification.promise_wait`), read again inside the append.
"""

from __future__ import annotations

import os
import sqlite3
from typing import Any, Mapping, Optional

from ..config.config import in_worker_context
from ..foundation.shared_reads import guarded_ro
from ..foundation.store_kanban import open_kanban_ro, query_workstreams_cards, read_snapshot, resolve_kanban_db_path
from ..projections.intervention_reads import current_block
from ..verification.plan_pins import pinned_choice, plan_pins
from ..verification.plan_review import DESKTOP, REQUEST_CHANGES, Plan, PlanRefused
from ..verification.promise_wait import promise_pins
from ..verification.retry_assessment import newest_run_id
from .plan_choice import STALE, before_recording, commit_choice
from .plan_review import plan_target
from .plan_revision import UNDELIVERED, deliver_recorded, original_brief, require_owner_process
from .retry_limit import RetryDecisionConflict, RetryStoreUnavailable, record_promise_approval

MOVED_WAIT = ("The amendment Card, its question or its promise changed since it was shown; nothing was recorded. Review "
              "it again.")


def record_desktop_choice(repo_slug: str, workstream: str, pins: Mapping[str, Any], why: Optional[str]) -> dict[str, Any]:
    """Record the choice ``pins`` name with its feedback ``why``, then deliver a request for changes.
    ``PermissionError`` in a worker; `PlanRefused` with nothing written when the plan is not the one reviewed. The same
    confirmation again returns the original decision and finishes a delivery that is still due."""
    require_owner_process()
    choice = str(pins["choice"])

    def standing(live: Plan) -> Optional[str]:
        prior = pinned_choice(live, pins, why)
        if prior is None and plan_pins(live, choice) != dict(pins):
            raise PlanRefused(STALE)
        if prior is None and why is not None:
            with before_recording():
                original_brief(live)  # a request that could never be delivered is refused before it is recorded
        return prior

    with before_recording():
        target = plan_target(repo_slug, workstream)
    decision_id, replayed = commit_choice(target, choice, why, DESKTOP, standing)
    out = {"decision_id": decision_id, "workstream": workstream, "replayed": replayed}
    if choice != REQUEST_CHANGES:
        return out
    try:
        card_id, reason = deliver_recorded(target, str(pins["version"]), decision_id)
    except Exception:  # even a host programming error may not take back the recorded decision
        card_id, reason = None, UNDELIVERED
    return {**out, "revision_card_id": card_id, "pending_reason": reason}


class PromiseCardUnknown(ValueError):
    """The Workstream has no such Card."""


def _live_pins(repo: Mapping[str, Any], workstream: str, card_id: str) -> Optional[dict[str, Any]]:
    path = resolve_kanban_db_path(None)
    try:
        with guarded_ro(path, lambda p, immutable: open_kanban_ro(p, strict=True, immutable=immutable)) as conn, \
                read_snapshot(conn):
            if conn is None:
                raise RetryStoreUnavailable("kanban.db is missing; the amendment Card cannot be read.")
            status, cards, runs = query_workstreams_cards(path, workstreams=[workstream], conn=conn,
                                                          include_card_fields=True)
            event = current_block(conn, card_id)
    except (sqlite3.Error, OSError):
        raise RetryStoreUnavailable("kanban.db is unreadable; the amendment Card cannot be read.") from None
    if status != "ok":
        raise RetryStoreUnavailable(f"kanban.db is {status}; the amendment Card cannot be read.")
    card = next((c for c in cards.get(workstream, []) if str(c["id"]) == card_id), None)
    if card is None:
        raise PromiseCardUnknown("That Workstream has no such amendment Card.")
    return promise_pins(card, repo=repo, workstream=workstream, board=os.path.realpath(path),
                        run_id=newest_run_id(runs.get(card_id)), event=event)


def record_desktop_promise(repo: Mapping[str, Any], pins: Mapping[str, Any], why: str) -> str:
    """The decision id of the owner's one approval of the promise change ``pins`` name, for the registered ``repo``.
    ``PermissionError`` in a worker; `RetryDecisionConflict` with nothing written once the Card was approved, or when
    its wait, scope, reason or original promise is not the one reviewed."""
    if in_worker_context():
        raise PermissionError("the promise approval is owner-only and refused in the factonio worker profile and Kanban "
                              "worker runs")
    workstream, card_id = str(pins["workstream"]), str(pins["amendment_card_id"])

    def same_wait() -> None:
        if _live_pins(repo, workstream, card_id) != dict(pins):
            raise RetryDecisionConflict(MOVED_WAIT)

    same_wait()
    return str(record_promise_approval(repo["slug"], workstream, pins["unit"], card_id, why, actor="human",
                                       still_waiting=same_wait)["decision_id"])
