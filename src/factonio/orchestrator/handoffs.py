"""Ask on each handoff. On the dispatcher's turn, recheck open questions and recover lost hooks."""

from __future__ import annotations

import logging
from typing import Any

from .. import ledger
from ..foundation.store_kanban import WORKSTREAM_SELECT, read_task_row, resolve_kanban_db_path
from ..foundation.vocabulary import StateUnknown
from ..ledger.questions import Conflict, questions
from ..ledger.store import asked_handoffs
from ..ledger.plans import START_LOST, amendment_request, governing_plan
from ..verification.retry_assessment import DIGEST_REASONS
from ..ledger.observations import observations
from . import RepairChanged, command_questions, decisions, repair_facts, review_facts, review_stamp
from .lost_starts import lost_starts, unreported_starts
from . import missed_reviews, sync_reviews
from .driver import handoff_candidates, starting_session

# Only reuse successful local checks from the preceding turn. Question and Card ids are distinct:
# a checked question is not evidence that no new question is due after an answer.
_Stamps = dict[tuple[str, str], tuple[Any, ...]]
_checked: _Stamps = {}


def _due(stream: str, card: Any, card_id: str) -> tuple[str, dict[str, Any] | None] | None:
    """Only a recorded result identifies a completed assignment."""
    events = ledger.read(stream)
    if card["status"] == "done":
        if any(e.type == "check.reported" and e.data["card_id"] == card_id for e in events):
            sync_reviews(stream, decisions.finished)
            return "review", None
        record = governing_plan(events)
        if record.submission and record.submission.data["card_id"] == card_id and record.origin:
            return "plan", review_facts(stream, "plan", record.origin.data["repository"], None)
        for kind in ("assessment", "design"):
            if event := next((e for e in observations(events, kind) if e.data["card_id"] == card_id), None):
                if kind == "assessment":
                    sync_reviews(stream, decisions.finished)
                return _reported(event)
    if card["status"] in ("blocked", "triage"):
        request = amendment_request(events, card_id)
        if request and request.data["reason"] in DIGEST_REASONS:
            return "promise_change", repair_facts(stream, "promise_change", card_id, request.data["unit"], local=True)
    if card["status"] == "blocked":
        from .worker_questions import worker_facts

        return "worker_question", worker_facts(stream, card_id)
    return None


def handoff_question(**kwargs: Any) -> bool:
    """Return true only when the handoff is known not to need a question."""
    card_id = kwargs.get("task_id")
    if not card_id:
        return False
    db = resolve_kanban_db_path(kwargs.get("board"))
    card = read_task_row(db, card_id, f"id, status, {WORKSTREAM_SELECT}")
    if not card or not (stream := card["workstream"]):
        return False
    try:
        due = _due(stream, card, card_id)
        if due is None:
            return False
        kind, facts = due
        if not facts or facts["card_id"] != card_id:
            return True
        return not decisions.ask(stream, kind, facts, starting_session(stream))["ok"]
    except (RepairChanged, Conflict):
        return False
    except (StateUnknown, ledger.LedgerUnavailable) as exc:
        logging.getLogger(__name__).warning("Cannot ask about %s yet: %s", card_id, exc)
        return False


def _missed_plans(current: _Stamps) -> None:
    from ..config.config import live_plan_approval, plan_approval_lock
    from ..ledger.plans import adopt_waiting, governing_plan

    for stream, events in ledger.histories("plan.submitted").items():
        plan = governing_plan(events)
        if not plan.origin or not plan.submission:
            continue
        try:
            with plan_approval_lock():
                from .plan_submission import repair_views
                key = (stream, "published views")
                current[key] = repair_views(stream, plan.submission, _checked.get(key))
                if live_plan_approval(plan.origin.data["repo"]).policy == "auto":
                    if not plan.adoption:
                        ledger.append(stream, adopt_waiting(plan.submission.id))
                    continue
            if any(not q.end and q.asked.data["kind"] == "plan" and q.asked.seq > plan.submission.seq
                   for q in questions(events).values()):
                continue
            facts = review_facts(stream, "plan", plan.origin.data["repository"], None)
            if facts:
                decisions.ask(stream, "plan", facts, starting_session(stream))
        except (Conflict, StateUnknown, OSError):
            continue


def _missed_handoffs(current: _Stamps) -> None:
    """Recover a lost hook without rereading completed Workstreams or polling the forge."""
    from ..foundation.store_kanban import open_board_ro

    command_questions.recover()
    with open_board_ro() as conn:
        missed_reviews(conn, decisions.finished)
    _missed_plans(current)
    asked = asked_handoffs()
    for stream, card, run, block in handoff_candidates():
        if stream and (stream, card, run, block) not in asked:
            handoff_question(task_id=card)
    for stream, history in ledger.histories("observation.recorded").items():
        try:
            history = _with_lost_starts(stream, history)
            reported = observations(history, "design") + observations(history, "assessment")
        except ledger.LedgerUnavailable as exc:  # a damaged record stops its own Workstream only
            logging.getLogger(__name__).warning("Cannot check %s: %s", stream, exc)
        else:
            again = {e.data["card_id"] for e in reported if e.data["kind"] == "assessment" and lost_starts(history, e.data["card_id"])}
            _missed_results(stream, reported, {a for a in asked if a[1] not in again}, current)


def _with_lost_starts(stream: str, history: list[ledger.Event]) -> list[ledger.Event]:
    """Write down which Cards the owner's answers started are deleted. The board is read after the record that names them."""
    from ..foundation.store_kanban import open_board_ro

    if not (waiting := unreported_starts(history)):
        return history
    with open_board_ro() as conn:
        gone = [c for c in waiting if not conn.execute("SELECT 1 FROM tasks WHERE id=?", (c,)).fetchone()]
    if not gone:
        return history
    ledger.append(stream, lambda events: [ledger.New("observation.recorded", "system", {"kind": START_LOST, "card_id": card}, cause=action)
                                          for card, action in unreported_starts(events).items() if card in gone])
    return ledger.read(stream)


def _missed_results(stream: str, reported: list[ledger.Event], asked: set[tuple[str, str, int | None, int | None]],
                    current: _Stamps) -> None:
    for event in reported:
        card, run = event.data["card_id"], event.data["run_id"]
        if (stream, card, run, None) in asked:
            continue
        key = (stream, card)
        try:
            stamp = (review_stamp(stream), run)
            if _checked.get(key) != stamp:
                kind, facts = _reported(event)
                if facts and facts["card_id"] == card:
                    decisions.ask(stream, kind, facts, starting_session(stream))
            current[key] = stamp
        except (RepairChanged, Conflict):
            continue
        except (OSError, StateUnknown) as exc:
            logging.getLogger(__name__).warning("Cannot check %s yet: %s", card, exc)


def _reported(event: ledger.Event) -> tuple[str, dict[str, Any] | None]:
    data = event.data
    if data["kind"] == "design":
        return "design", review_facts(event.stream, "design", data["repository"], data["unit"])
    return "retry_limit", repair_facts(event.stream, "retry_limit", data["card_id"], data["unit"], local=True)


def check_questions() -> None:
    current: _Stamps = {}
    for events in ledger.histories("decision.asked", unanswered_by="decision.made").values():
        for q in questions(events).values():
            if q.end:
                continue
            try:
                if q.asked.data["kind"] in ("plan", "design"):
                    key = (q.asked.stream, q.asked.id)
                    stamp = review_stamp(q.asked.stream)
                    if _checked.get(key) != stamp:
                        decisions.check_question(q)
                    current[key] = stamp
                else:
                    decisions.check_question(q)
            except Conflict:
                continue
            except (StateUnknown, OSError) as exc:
                logging.getLogger(__name__).warning("Question %s stays open: %s", q.asked.id, exc)
    _missed_handoffs(current)
    _checked.clear()
    _checked.update(current)
