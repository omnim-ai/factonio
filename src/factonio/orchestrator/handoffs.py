"""Ask on each handoff. On the dispatcher's turn, recheck open questions and recover lost hooks."""

from __future__ import annotations

import logging
from typing import Any

from .. import ledger
from ..foundation.store_kanban import WORKSTREAM_SELECT, read_task_row, resolve_kanban_db_path
from ..foundation.vocabulary import StateUnknown
from ..ledger.questions import Conflict, questions
from ..ledger.store import asked_handoffs
from ..verification.panel import classify_phase_from_card, parse_unit_slug
from ..verification.retry_assessment import amendment_stamps
from ..verification.review_correction import assessment_stamps
from . import RepairChanged, command_questions, decisions, repair_facts, review_facts, review_stamp
from . import missed_reviews, sync_reviews
from .driver import handoff_candidates, starting_session

# Only reuse successful local checks from the preceding turn. Question and Card ids are distinct:
# a checked question is not evidence that no new question is due after an answer.
_Stamps = dict[tuple[str, str], tuple[Any, ...]]
_checked: _Stamps = {}


def _due(stream: str, phase: str | None, card: Any, card_id: str) -> tuple[str, dict[str, Any] | None] | None:
    """The kind of question this handoff may need, and its facts."""
    if card["status"] == "done" and phase == "define":
        from ..ledger.plans import governing_plan
        record = governing_plan(ledger.read(stream))
        return "plan", review_facts(stream, "plan", record.origin.data["repository"], None) if record.origin else None
    if card["status"] == "done" and phase == "design":
        repository, _, unit = assessment_stamps(card["body"])
        return "design", review_facts(stream, "design", repository, unit) if repository else None
    if card["status"] == "done" and phase == "assess":
        return "retry_limit", repair_facts(stream, "retry_limit", card_id, parse_unit_slug(card["body"]), local=True)
    if phase == "define" and card["status"] in ("blocked", "triage") and amendment_stamps(card["body"])[1]:
        return "promise_change", repair_facts(stream, "promise_change", card_id, parse_unit_slug(card["body"]), local=True)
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
    card = read_task_row(db, card_id, f"id, title, body, skills, status, {WORKSTREAM_SELECT}")
    if not card or not (stream := card["workstream"]):
        return False
    phase = classify_phase_from_card(card)
    try:
        if card["status"] == "done" and (phase or "").startswith(("verify", "assess")):
            sync_reviews(stream, decisions.finished)
            if phase != "assess":
                return True
        due = _due(stream, phase, card, card_id)
        if due is None:
            return False
        kind, facts = due
        if not facts or facts["card_id"] != card_id:
            return True
        return not decisions.ask(stream, kind, facts, starting_session(stream))["ok"]
    except (RepairChanged, Conflict):
        return False
    except StateUnknown as exc:
        logging.getLogger(__name__).warning("Cannot ask about %s yet: %s", card_id, exc)
        return False


def _missed_limits() -> None:
    from ..ledger.store import asked_limits
    from ..trail import merge_only_rows
    from ..verification.merge_only import open_questions
    from . import limit_facts

    if pending := open_questions(merge_only_rows()):
        seen = asked_limits()
        for row in pending:
            if row["id"] not in seen:
                try:
                    decisions.ask(row["workstream"], "merge_only", limit_facts(row), row["evidence"]["session"] or None)
                except Conflict:
                    continue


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
    _missed_limits()
    with open_board_ro() as conn:
        missed_reviews(conn, decisions.finished)
    _missed_plans(current)
    candidates = handoff_candidates()
    if not candidates:
        return
    asked = asked_handoffs()
    for stream, card, run, block, review in candidates:
        if not stream or (stream, card, run, block) in asked:
            continue
        try:
            if not review:
                handoff_question(task_id=card)
                continue
            key = (stream, card)
            stamp = (review_stamp(stream), run)
            if _checked.get(key) == stamp or handoff_question(task_id=card):
                current[key] = stamp
        except (OSError, StateUnknown) as exc:
            logging.getLogger(__name__).warning("Cannot check %s yet: %s", card, exc)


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
