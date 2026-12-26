"""Save the owner's answer to a worker's question once, then resume exactly the Card that asked (Thin Shell).

One submission runs under `guarded_resume.submission_lock`, which every pause also takes, so a pause is either seen here
or waits until the release is over. The answer is one comment and one ``worker_answer`` Trail row. Both are written while
Hermes's board transaction is open and the Trail commits first, so the comment exists only if its row does. The comment
is what makes a saved answer count (`projections.worker_answers.saved_answer`). The release goes only through
`guarded_resume.resume_saved_wait` with the wait stored in that row; a retry reads the same row and never rebuilds it.

Lock order: spawn lock, `kanban.db`, `trail.db`. A failed commit is settled by a fresh read, never by trying again.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from typing import Optional

from ..config.config import in_worker_context
from ..projections import worker_answers as core
from ..projections.guarded_resume import ResumeOutcome
from ..projections.intervention_reads import load_answer, load_question, load_question_key
from ..trail import log_decision_once, new_decision_id
from . import guarded_resume
from .common import facade


def unavailable_reasons(workstreams: Iterable[str]) -> dict[str, Optional[str]]:
    """``{workstream: why nothing can be sent for it now, or None}``. Reads only."""
    names = sorted(set(workstreams))
    if not names:
        return {}
    worker, host = in_worker_context(), guarded_resume.host_supported()
    return {ws: core.unavailable_reason(worker=worker, host=host, paused=paused)
            for ws, paused in facade().listed_paused(names).items()}


def explain(current_key: Optional[str], pins: Mapping[str, str]) -> core.AnswerRefused:
    """Why ``pins`` are not an action served now: the answer already saved, a newer question or a closed one."""
    try:
        held = load_answer(pins["request_key"])
    except Exception:
        return core.unconfirmed(core.UNREADABLE)
    return core.refusal(current_key, held, pins) or core.replaced()


def _write(conn: sqlite3.Connection, board: guarded_resume.BoardFile, card_id: str, pins: Mapping[str, str],
           row_id: str) -> None:
    """The comment and its Trail row on the locked board, or `core.AnswerRefused` with nothing kept."""
    add_comment = guarded_resume.host_add_comment()
    workstream, asked = load_question(conn, card_id)
    refusal = core.refusal(asked.key if asked else None, load_answer(pins["request_key"]), pins)
    if refusal is not None:
        raise refusal
    label = asked.label(pins["option_id"]) if asked else None
    if asked is None or label is None or pins["intent"] != core.intent(asked, core.ANSWER_OP, pins["option_id"]):
        raise core.replaced()
    body = core.comment_body(asked, label, row_id)
    comment_id = add_comment(conn, card_id, core.COMMENT_AUTHOR, body)
    wait = core.wait_of(asked, board, workstream, card_id, comment_id)
    if guarded_resume.wait_refusal(conn, wait) is not None:
        raise core.unproven()
    log_decision_once(
        core.ANSWER_DECISION, existing=lambda _conn: None, row_id=row_id, actor="human", card_id=card_id,
        workstream=workstream, why=f"The owner chose: {label}",  # no result: only its comment proves it was saved
        evidence=core.answer_evidence(asked, pins["option_id"], core.comment_digest(core.COMMENT_AUTHOR, body), wait))


def _save(card_id: str, pins: Mapping[str, str]) -> core.Answer:
    row_id, failed = new_decision_id(), False
    try:
        with guarded_resume.answer_board() as (conn, board):
            _write(conn, board, card_id, pins, row_id)
    except (core.AnswerRefused, guarded_resume.Refused):
        raise
    except Exception:  # Hermes, SQLite or the filesystem: what was committed is read below, never assumed
        failed = True
    try:
        answer = load_answer(pins["request_key"])
    except Exception:
        raise core.unconfirmed(core.SAVE_UNCONFIRMED) from None
    if answer is None or answer.id != row_id:
        raise core.not_saved("unavailable") if failed else core.unconfirmed(core.SAVE_UNCONFIRMED)
    return answer


def _held(pins: Mapping[str, str]) -> core.Answer:
    """The saved answer a ``resume`` names. Whether its question still waits is proven by the release itself."""
    try:
        answer = load_answer(pins["request_key"])
    except Exception:
        raise core.unconfirmed(core.UNREADABLE) from None
    if answer is None:
        raise core.replaced()
    return answer


def _require_released(outcome: ResumeOutcome, card_id: str, op: str, answer: core.Answer) -> None:
    """Return only for a release. A refused one leaves the saved answer waiting only if its question still waits: that is
    read again, under the caller's submission lock, because another submission or client may have ended the wait."""
    if outcome.state == "released":
        return
    if outcome.state == "refused":
        try:
            current = load_question_key(card_id)
        except Exception:
            raise core.unconfirmed(core.RESUME_UNCONFIRMED) from None
        raise core.unreleased(op, current, answer)
    raise core.unconfirmed(core.RESUME_UNCONFIRMED)


def submit(card_id: str, workstream: str, pins: Mapping[str, str]) -> None:
    """Run one submission of ``pins`` (`core.pins_of`) for ``card_id``; it returns only once the Card is released. Else
    `core.AnswerRefused` says what is and is not done."""
    try:
        with guarded_resume.submission_lock():
            reason = unavailable_reasons([workstream])[workstream]
            if reason is not None:
                raise core.AnswerRefused("conflict", reason)
            answer = _save(card_id, pins) if pins["op"] == core.ANSWER_OP else _held(pins)
            _require_released(guarded_resume.resume_saved_wait(answer.wait), card_id, pins["op"], answer)
    except guarded_resume.Refused as exc:  # before any write: the release reports its own refusals as an outcome
        raise core.not_started(pins["op"], str(exc)) from None
