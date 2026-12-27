"""Starting the one first action each recorded Retry-limit decision allows, without a chat (Thin Shell).

`on_dispatch_tick` is Hermes's public ``on_kanban_dispatch_tick``: one indexed lookup on the dispatch thread and, only
when a decision is due, one drain thread per board. `drain` claims at most `BATCH` due decisions and `reconcile` settles
each under the same locks, guards and Card creation point a manual request uses. An action found on the board, whoever
started it, is never repeated; its Card, not a wake or an intent, is what counts as queued. Every changed outcome is one
``retry_continuation`` row on the assessment Card (`trail.retry_continuations`), read with ``hermes factonio trail --card``.

shortcut: without dispatcher ticks nothing advances and the elapsed time still counts; upgrade once Hermes offers a timer.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any, Optional

from ..config.config import in_worker_context, kanban_spawn_lock, plan_approval_lock
from ..foundation.store_kanban import (
    CardCreationRefused, WorkstreamOnOtherBoard, ensure_route, open_board, preflight_card_creation, read_task_row,
    resolve_kanban_db_path,
)
from ..foundation.vocabulary import StateUnknown, scrub_public
from ..trail import query_decisions_in_append_order
from ..trail.retry_continuations import CONTINUATION_DECISION, Continuation, claim, due_now, enroll_on, retry_continuation, settle
from ..trail.store import parse_iso
from ..verification.retry_wake_notice import (
    AMENDMENT_REASON, FIRST_ACTION, OWNER, ROUTE_OWED, Outcome, continued_unit, elapsed, failure, first_action_brief,
    first_action_key, is_running, observed_drift, pin_gaps, replaces_escalation, result_of, reviewed_gaps, routed,
    retired, schedule, target_label, timely, unproven, verification_handoff, way_on,
)
from .build import spawn_build_locked
from .common import AutomaticStart, unit_field
from .guards import WorkstreamClosed, guard_closed_workstream, retry_decisions
from .pause_owner import WorkstreamArchived
from .plan_checkpoint import PlanApprovalRequired, PlanStateUnknown
from .retry_limit import RetryDecisionConflict, RetryLimitReached, spawn_amendment_locked
from .retry_pins import (
    ContinuationRefused, card_runs, evidence_digest, last_look, live_delivery, read_pins, registered, require_current,
    settings_now, settled_action,
)

_log = logging.getLogger("factonio.retry_continuation")
BATCH = 10
LEASE_S = 90.0
THREAD_NAME = "factonio-retry-continuation"
_DRAINING: set[str] = set()
_DRAINING_LOCK = threading.Lock()


Existing = Callable[[sqlite3.Connection], Optional[str]]


def pin_decision(repo: Mapping[str, Any], workstream: str, unit: Optional[str], choice: str, *,
                 board: Optional[str], approved: Optional[str] = None) -> Callable[..., Existing]:
    """Read, before the choice is validated, the evidence it is made on. The result turns `log_decision_once`'s
    ``existing`` into one that also schedules the first action of ``decision_id`` in the same transaction.

    The evidence is read again there: a change in between is never pinned in place of what was accepted, it is recorded as
    unproven, and so is evidence that contradicts the ``reviewed`` terms of a reviewed decision. Missing proof never
    refuses the owner's decision, which then starts nothing, unless it was ``approved`` on named evidence
    (`evidence_token`): other evidence then raises `RetryDecisionConflict`, and nothing is recorded."""
    accepted = read_pins(repo, workstream, unit, choice, board=board)

    def replaced() -> RetryDecisionConflict:
        return RetryDecisionConflict("the evidence changed since this decision was approved; nothing was recorded. Read the "
                                     "assessment again and ask for a new approval")
    if approved is not None and evidence_digest(accepted) != approved:
        raise replaced()

    def enrolling(existing: Existing, decision_id: str, reviewed: Optional[Mapping[str, Any]] = None) -> Existing:
        def check(conn: sqlite3.Connection) -> Optional[str]:
            found = existing(conn)
            if found is None:
                gaps = [*accepted["gaps"], *(reviewed_gaps(accepted, reviewed) if accepted.get("target") else ())]
                if read_pins(repo, workstream, unit, choice, board=board) != accepted:
                    if approved is not None:
                        raise replaced()
                    gaps.append("the evidence changed while the decision was recorded")
                pins = {**accepted, "gaps": gaps, "reviewed": reviewed is not None}
                enroll_on(conn, decision_id, os.path.realpath(resolve_kanban_db_path(board)), pins, time.time())
            return found
        return check
    return enrolling


def _final(reason: str, detail: str) -> Outcome:
    return Outcome("stale", reason, detail, release="review the current evidence with the owner")


def _refusal(exc: Exception, workstream: str, attempts: int) -> Outcome:
    """The outcome of a refused or failed check. Only a gate somebody releases is a hold; anything unrecognised is a
    failure that is retried and then escalated, never a hold."""
    detail = str(exc)[:500]
    if isinstance(exc, ContinuationRefused):
        return exc.outcome
    if isinstance(exc, WorkstreamArchived | WorkstreamClosed | WorkstreamOnOtherBoard):
        return _final({WorkstreamArchived: "archived", WorkstreamClosed: "closed"}.get(type(exc), "other_board"), detail)
    if isinstance(exc, CardCreationRefused):
        return Outcome("held", "paused", detail, OWNER, f"the owner resumes Workstream {workstream!r}")
    if isinstance(exc, PlanApprovalRequired) and not isinstance(exc, PlanStateUnknown):
        return Outcome("held", "plan_approval", detail, OWNER, "the owner approves the plan or its Design")
    return failure(f"{type(exc).__name__}: {detail}", attempts,
                   "refused" if type(exc) in (ValueError, RetryLimitReached) else "transient")


def _start(item: Continuation, repo: dict[str, Any], board: Optional[str], held: Optional[str] = None) -> None:
    """Start the action, or with a hold that is ``held`` only ask every other check whether it could start."""
    pins, key = item.pins, item.decision_id
    workstream, unit, start = pins["workstream"], pins["unit"], AutomaticStart(key, pins["assessment"]["card_id"], item, held)
    brief = first_action_brief(pins, key)
    if FIRST_ACTION[pins["effect"]] == "amendment":
        spawn_amendment_locked(repo, workstream, unit, AMENDMENT_REASON[pins["choice"]], brief, None, None, board,
                               start=start)
        return
    route, build = pins["route"], read_task_row(resolve_kanban_db_path(board), pins["build"]["card_id"], "title")
    spawn_build_locked(repo, workstream, str((build or {}).get("title") or f"Continue {continued_unit(pins)}"), brief,
                       parents=None, session_id=None, board=board, idempotency_key=first_action_key(key),
                       base_branch=None if pins["integration"] else route["base_branch"], stack_parent_pr=route["stack_parent_pr"],
                       repro_test_path=None, clean_unit=unit, allow_closed=False, seed_branch=route["seed_branch"],
                       start=start)


def _advance(item: Continuation, board: Optional[str]) -> tuple[Outcome, Any]:
    """``(outcome, first action's Card)`` of one check under both locks; a refusal raises before anything is created. A
    decision whose automatic start ended is only observed."""
    pins = item.pins
    found, card = settled_action(board, pins, item.decision_id)
    found = found or unproven(pins) or retired(item.outcome)
    if found is not None:
        return found, card
    repo = registered(pins)
    require_current(repo, pins, board=board)
    preflight_card_creation(pins["workstream"], board)
    if FIRST_ACTION[pins["effect"]] == "handoff":  # work for the PM: the gates of a Card hold it too
        _require_eligible(pins, board)
        return Outcome("handoff", "verification_problem", "the owner found the fault in verification: no Build follows",
                       release="the verification evidence is repaired and the delivery is verified again"), None
    _start(item, repo, board)
    found, card = settled_action(board, pins, item.decision_id)  # only the board proves the Card
    return found or failure("the requested Card is not on the board", item.attempts + 1), card


def _require_eligible(pins: Mapping[str, Any], board: Optional[str]) -> None:
    """Raises unless the Workstream is open and, last, everything the decision rests on still holds: what only creating a
    Card checks otherwise."""
    guard_closed_workstream(pins["workstream"], board, None)
    last_look(pins, settings_now(pins), board=board)


def _held(item: Continuation, board: Optional[str], hold: Outcome) -> Outcome:
    """``hold``, or why the action could not start without it either. Asked once, when the hold is first seen: a hold that
    cannot show the action was otherwise ready stays one, without credit."""
    if item.outcome == hold.key:
        return hold
    try:
        if FIRST_ACTION[item.pins["effect"]] == "handoff":
            _require_eligible(item.pins, board)
        else:
            _start(item, registered(item.pins), board, hold.reason)
    except Exception as exc:
        why = _refusal(exc, str(item.pins["workstream"]), item.attempts + 1)
        return why if why.disposition == "stale" else hold._replace(eligible=False)
    return hold


def _checked(item: Continuation, board: Optional[str]) -> tuple[Outcome, Any]:
    try:
        return _advance(item, board)
    except Exception as exc:
        outcome = _refusal(exc, str(item.pins.get("workstream")), item.attempts + 1)
        if outcome.disposition != "held":
            raise
        return _held(item, board, outcome), None


def check(item: Continuation, board: Optional[str]) -> tuple[Outcome, Any]:
    """One full check of ``item``: never raises, and never turns an unexpected error into a hold."""
    try:
        with kanban_spawn_lock(resolve_kanban_db_path(board)), plan_approval_lock():
            outcome, card = _checked(item, board)
    except Exception as exc:
        _log.info("factonio retry continuation %s: %s", item.decision_id, exc)
        outcome, card = _refusal(exc, str(item.pins.get("workstream")), item.attempts + 1), None
    return _decide_again(item, board, outcome), card


def _decide_again(item: Continuation, board: Optional[str], outcome: Outcome) -> Outcome:
    """``outcome`` with the steps that work now, also for a request by hand, when it leaves the owner's decision unused: a
    re-run of the assessment may have ended it, and an archived Build is not assessed again."""
    if outcome.reason not in ("evidence_changed", "missing_proof"):
        return outcome
    card_id, build = item.assessment_card_id, (item.pins.get("build") or {}).get("card_id")
    try:
        _, replaced = retry_decisions(str(item.pins["workstream"]), {card_id: card_runs(board, card_id)})
        card = None if build is None else read_task_row(resolve_kanban_db_path(board), build, "status")
    except (ValueError, sqlite3.Error, OSError, StateUnknown):
        return outcome
    ended = card_id in replaced and replaced[card_id].decision_id == item.decision_id
    return outcome._replace(release=way_on(item.pins, ended=ended, archived=build if (card or {}).get("status") == "archived" else None))


def _card_facts(card: Any, board: Optional[str], source_card: str, origin: Optional[str]) -> dict[str, Any]:
    """The Card as the board shows it at this check: a queued Card is not a running one, which needs an open run. The proven
    first action (``origin``: who started it) also gets the completion route its creator may not have lived to record; no
    other Card does."""
    if card is None:
        return {}
    card_id = str(card["id"])
    runs = card_runs(board, card_id)
    newest = runs[-1] if runs else {}
    facts = {"card_id": card_id, "status": card["status"], "created_at": card["created_at"],
             "running": is_running(card, newest), "run_id": newest.get("id")}
    if origin is None:
        return facts
    with open_board(board) as conn:
        return {**facts, "completion_routing": ensure_route(conn, card_id, source_card, automatic=origin == "automatic")}


def _counted(item: Continuation) -> Optional[str]:
    """The earlier observation that already counts toward the target: each decision counts once, by its first one."""
    return next((str(r["id"]) for r in query_decisions_in_append_order((CONTINUATION_DECISION,), workstream=item.pins["workstream"])
                 if r["evidence"].get("decision_id") == item.decision_id and r["evidence"].get("within_target") is True), None)


def _drift(item: Continuation, outcome: Outcome, action: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """How the delivery moved after the action was admitted, asked once: when the Card is first seen and no worker ran on it
    yet, since its own work moves the delivery too. It changes neither the admission nor the Card."""
    if outcome.disposition != "queued" or item.outcome.startswith("queued") or action.get("run_id") is not None:
        return None
    try:
        live = live_delivery(registered(item.pins), item.pins)
    except Exception:  # only a report: whatever fails here, the Card it is about is still recorded
        live = None
    return observed_drift(item.pins, live)


def _evidence(item: Continuation, outcome: Outcome, card: Any, action: dict[str, Any], now: float, due_at: Optional[float],
              origin: str, admitted: Mapping[str, Any]) -> dict[str, Any]:
    pins, counted, observed = item.pins, _counted(item), None
    with contextlib.suppress(KeyError, ValueError, TypeError, AttributeError):  # an admission that does not say when earns no credit
        observed = parse_iso(admitted["observed_at"]).timestamp()
    took = elapsed(parse_iso(item.recorded_at).timestamp(), now, None if card is None else float(card["created_at"]), observed)
    target = None if not pins.get("target") else target_label(pins["repo"]["repo"], pins["target"])
    extra: dict[str, Any] = {}
    if outcome.disposition == "handoff":
        extra["handoff"] = verification_handoff(pins)
    if pin_gaps(pins):
        extra["missing_proof"] = pin_gaps(pins)
    if card is not None:
        extra.update(admitted=admitted or None, drift=_drift(item, outcome, action))
    return {"schema": 1, "decision_id": item.decision_id, "choice": pins.get("choice"), "effect": pins.get("effect"),
            "assessment": pins.get("assessment"), "reviewed_delivery": target, "reviewed_base": (pins.get("target") or {}).get("base_branch"),
            "review": pins.get("round"), **unit_field(pins.get("unit")),
            "disposition": outcome.disposition, "reason": outcome.reason, "responsible": outcome.responsible,
            "release": outcome.release, "origin": origin, "recorded_at": item.recorded_at, "elapsed_s": took,
            "within_target": counted is None and timely(outcome, origin, took), "counted_in": counted, "attempts": item.attempts + 1,
            "next_check_at": due_at, "action": action, **extra}


def reconcile(item: Continuation, board: Optional[str]) -> Outcome:
    """Check one claimed decision and record what changed with its next check."""
    outcome, card = check(item, board)
    recorded = None if card is None else retry_continuation(item.decision_id)
    admitted: Mapping[str, Any] = (recorded and recorded.admitted) or {}
    proven = str(admitted.get("origin")) if outcome.disposition == "queued" else None
    try:
        action = _card_facts(card, board, item.assessment_card_id, proven)
    except (sqlite3.Error, OSError, StateUnknown, ValueError) as exc:  # the Card exists: only its observation is retried
        action = {"card_id": str(card["id"])}
        outcome = failure(f"the created Card cannot be observed ({type(exc).__name__})", item.attempts + 1)._replace(
            card_id=str(card["id"]))
    outcome = routed(outcome, action.get("completion_routing"), item.attempts + 1)
    now, failed = time.time(), outcome.disposition in ("retrying", "escalated") or outcome.reason in ROUTE_OWED
    attempts = item.attempts + 1 if failed else 0
    due_at = schedule(outcome, attempts, now)
    pins = item.pins
    settle(item, outcome.key, attempts=attempts, due_at=due_at, replaces_escalation=replaces_escalation(outcome),
           row=scrub_public({
        "workstream": pins["workstream"], "repo_slug": (pins.get("repo") or {}).get("slug"), "phase": "build",
        "card_id": item.assessment_card_id, "why": outcome.detail,
        "result": result_of(outcome), "evidence": _evidence(
            item, outcome, card, action, now, due_at, proven or ("unknown" if outcome.disposition == "conflict" else "automatic"), admitted)}))
    return outcome


def drain(board: Optional[str]) -> list[Outcome]:
    """Reconcile at most `BATCH` due decisions of ``board``, longest due first; a claim that is interrupted is due
    again after `LEASE_S`. One decision's failure never keeps the others from their turn."""
    key, started, out = os.path.realpath(resolve_kanban_db_path(board)), time.time(), []
    for _ in range(BATCH):
        item = claim(key, started, LEASE_S)
        if item is None:
            break
        try:
            out.append(reconcile(item, board))
        except Exception as exc:  # its lease ends by itself: nothing to undo
            _log.warning("factonio retry continuation %s could not be recorded: %s", item.decision_id, exc)
    return out


def _run(board: Optional[str], key: str) -> None:
    try:
        if not in_worker_context():
            drain(board)
    except (sqlite3.Error, OSError, StateUnknown) as exc:
        _log.warning("factonio retry continuation: the due decisions cannot be read: %s", exc)
    finally:
        with _DRAINING_LOCK:
            _DRAINING.discard(key)


def on_dispatch_tick(**kwargs: Any) -> None:
    """Start the board's drain when a decision is due. Not a daemon thread: a one-shot dispatcher finishes it."""
    if kwargs.get("dry_run"):
        return
    board = kwargs.get("board")
    try:
        key = os.path.realpath(resolve_kanban_db_path(board))
        if not due_now(key, time.time()):
            return
    except (sqlite3.Error, OSError, StateUnknown, ValueError) as exc:
        _log.warning("factonio retry continuation: the due decisions cannot be read: %s", exc)
        return
    with _DRAINING_LOCK:
        if key in _DRAINING:
            return
        _DRAINING.add(key)
    try:
        threading.Thread(target=_run, args=(board, key), name=THREAD_NAME).start()
    except RuntimeError:  # no new thread: the next tick asks again
        with _DRAINING_LOCK:
            _DRAINING.discard(key)
