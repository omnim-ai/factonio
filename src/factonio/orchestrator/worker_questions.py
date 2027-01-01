"""Ask about a structured worker stop. Deliver an answer only to that same stop."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import Any

from ..foundation.store_kanban import WORKSTREAM_SELECT, board_id, board_mark, continues_from, open_board_ro, read_snapshot
from ..foundation.vocabulary import StateUnknown
from ..ledger import Event
from ..ledger.questions import questions
from ..projections import intervention_reads, interventions
from ..projections.guarded_resume import SavedWait, terms_digest
from ..trail.store import query_trail_ro, resolve_db_path
from ..verification.review_correction import assessment_stamps
from . import guarded_resume as guard
from .common import facade


def worker_terms(f: dict[str, Any]) -> dict[str, Any]:
    why = f["why"]
    if f["recommendation"]:
        why += "\nRecommendation: " + f["recommendation"]["why"]
    return {"question": f["headline"], "why": why, "blocks": f"Card {f['card_id']}",
            "recommended": (f["recommendation"] or {}).get("option_id", "go_on"),
            "options": f["options"] or [{"id": "go_on", "label": "Go on", "consequence": "Resume this Card with your note."}]}


def _read(conn: sqlite3.Connection, stream: str, card: str, mark: list[Any] | None = None) -> dict[str, Any] | None:
    task = conn.execute(f"SELECT status, body, {WORKSTREAM_SELECT} FROM tasks WHERE id=?", (card,)).fetchone()
    if not task or task[0] != "blocked" or task[2] != stream:
        return None
    event = intervention_reads.current_block(conn, card)
    if not event or event["kind"] != "blocked" or event["payload"].get("kind") != "needs_input":
        return None
    with closing(query_trail_ro(resolve_db_path(None))) as trail:
        rows = intervention_reads.card_trail_rows(trail, card)
    row = interventions.bind(event, rows)
    if not row or row["decision"] != interventions.REQUEST_DECISION:
        return None
    request, _ = interventions.validate_request(row["evidence"])
    repository, unit = _worker_scope(stream, card, task[1])
    repo = facade().get_repo(repository) if repository else None
    if not request or not repo:
        raise StateUnknown("Cannot read the worker's request or Repository.", stream)
    brief = interventions.reply_brief(task[0], card, None, {"event": event, "rows": rows}, None, None, (repo["path"],))
    if brief["provenance"] != "structured":
        return None
    if mark is not None and not continues_from(conn, mark):
        return None
    return dict(card_id=card, run_id=event["run_id"], block=event["id"], request_id=row["id"], key=brief["request_key"],
                board=board_id(), board_mark=mark if mark is not None else board_mark(conn),
                slug=repo["slug"], repository=repo["repo"], unit=unit, terms=terms_digest(request),
                **{k: brief[k] for k in ("headline", "why", "options", "recommendation")})


def _worker_scope(stream: str, card: str, instructions: str) -> tuple[str | None, str | None]:
    from .. import ledger
    from ..ledger.builds import builds
    from ..ledger.observations import assessment_assignments
    from ..ledger.plans import governing_plan
    from ..verification.review_record import assigned_check

    events = ledger.read(stream)
    for unit, group in builds(events).items():
        for attempt in group.attempts:
            if attempt.card_id == card:
                return attempt.start.data["repo"], unit
    if assigned := assessment_assignments(events).get(card):
        return assigned["repository"], assigned["unit"]
    if check := assigned_check(events, card):
        return check[0].opened.data["repo"], check[0].opened.data["unit"]
    plan = governing_plan(events)
    if plan.card_id == card and plan.origin and plan.request:
        return plan.origin.data["repository"], plan.request.data.get("unit")
    # A worker may ask before its assignment has a start event (Design, for example).
    repository, _, assigned_unit = assessment_stamps(instructions)
    return repository, assigned_unit


def worker_facts(stream: str, card: str, mark: list[Any] | None = None) -> dict[str, Any] | None:
    try:
        with open_board_ro() as conn, read_snapshot(conn):
            return _read(conn, stream, card, mark)
    except (sqlite3.Error, OSError, ValueError) as exc:
        raise StateUnknown("Cannot check the worker's question. Try again.", stream) from exc


class WorkerRelease:
    question: dict[str, Any] | None = None

    def __init__(self, request: Event, events: list[Event]):
        decision = next(e for e in events if e.id == request.cause)
        self.q = questions(events)[str(decision.cause)]
        self.facts = self.q.asked.data["facts"]
        self.card = self.facts["card_id"]
        self.stream = request.stream
        self.label = self.q.option(decision.data["option"])["label"]
        note = decision.data["note"]
        self.body = (f"Owner's answer: {self.label}\n\nQuestion: {self.facts['headline']}\n"
                     + (f"Note: {note}\n" if note else "") + f"Recorded as decision {decision.id}.")
        self.result: dict[str, Any] = {}

    def _went_on(self) -> bool:
        """This answer is on the Card and the Card left that stop since: it was released before the record could say so."""
        try:
            with open_board_ro() as conn, read_snapshot(conn):
                if board_id() != self.facts["board"] or not continues_from(conn, self.facts["board_mark"]):
                    return False
                return bool(conn.execute(
                    "SELECT EXISTS(SELECT 1 FROM task_comments WHERE task_id=? AND author='owner' AND body=?) AND "
                    "EXISTS(SELECT 1 FROM task_events WHERE task_id=? AND kind='unblocked' AND id>?)",
                    (self.card, self.body, self.card, self.facts["block"])).fetchone()[0])
        except (sqlite3.Error, OSError) as exc:
            raise StateUnknown("Cannot check whether the Card went on. Try again.", self.stream) from exc

    def look(self) -> str:
        if worker_facts(self.stream, self.card, self.facts["board_mark"]) != self.facts:
            if self._went_on():
                self.result = {"card_id": self.card}
                return "done"
            self.result = {"error": "The Card no longer waits for this answer."}
            return "refused"
        if not guard.host_supported():
            self.result = {"error": guard.WAIT_FOR_HOST}
            return "wait"
        return "release"

    def perform(self, step: str) -> str:
        f = self.facts
        try:
            with guard.answer_board() as (conn, board):
                try:
                    add_comment = guard.host_add_comment()
                except AttributeError:
                    return "wait"
                if _read(conn, self.stream, self.card, f["board_mark"]) != f:
                    raise guard.Refused("wait_changed")
                # Look under the board writer too: a crash can leave the comment but no release.
                sql = "SELECT id FROM task_comments WHERE task_id=? AND author='owner' AND body=?"
                row = conn.execute(sql, (self.card, self.body)).fetchone()
                comment = row[0] if row else add_comment(conn, self.card, "owner", self.body)
                wait = SavedWait(*board, self.stream, self.card, f["block"], f["run_id"], f["request_id"], f["terms"], comment)
                if not conn.execute(sql + " AND id=?", (self.card, self.body, comment)).fetchone() or guard.wait_refusal(conn, wait):
                    raise guard.Refused("wait_changed")
        except guard.Refused:
            # Never run the board health check while holding its writer.
            return self.look()
        outcome = guard.resume_saved_wait(wait)
        if outcome.state == "released":
            self.result = {"card_id": self.card, "event": outcome.event_id}
            return "done"
        return self.look()

    def confirmed(self) -> None:
        from .driver import subscribe_starting_session

        if session := self.q.asked.data["session"]:
            subscribe_starting_session(self.stream, session, self.card)

    def told(self) -> str:
        return self.label + ": " + self.result.get("error", f"Card {self.card} is continuing.")
