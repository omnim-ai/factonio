"""Ask about a structured worker stop. Deliver an answer only to that same stop."""

from __future__ import annotations

import sqlite3
from typing import Any

from ..foundation.store_kanban import WORKSTREAM_SELECT, board_id, board_mark, continues_from, open_board_ro, read_snapshot
from ..foundation.vocabulary import StateUnknown
from ..ledger import Event, read
from ..ledger.events import recorded
from ..ledger.questions import questions
from ..projections import intervention_reads, interventions, worker_wait
from ..projections.guarded_resume import SavedWait, first_release
from . import guarded_resume as guard
from .common import facade, require_active_board
from .question_terms import same_facts


def worker_terms(f: dict[str, Any]) -> dict[str, Any]:
    why = f["why"]
    if f["recommendation"]:
        why += "\nRecommendation: " + f["recommendation"]["why"]
    return {"question": f["headline"], "why": why, "blocks": f"Card {f['card_id']}",
            "recommended": (f["recommendation"] or {}).get("option_id", "go_on"),
            "options": f["options"] or [{"id": "go_on", "label": "Go on", "consequence": "Resume this Card with your note."}]}


def _read(conn: sqlite3.Connection, stream: str, card: str, mark: list[Any] | None = None) -> dict[str, Any] | None:
    history = read(stream)
    require_active_board(stream, history, conn)
    task = conn.execute(f"SELECT status, {WORKSTREAM_SELECT} FROM tasks WHERE id=?", (card,)).fetchone()
    if not task or task[0] not in ("blocked", "triage") or task[1] != stream:
        return None
    event = intervention_reads.current_block(conn, card)
    if not event or event["kind"] != ("blocked" if task[0] == "blocked" else "block_loop_detected"):
        return None
    count = event["payload"].get("recurrences")
    if event["payload"].get("kind") != "needs_input" or type(count) is not int or count < 1:
        return None
    rows = intervention_reads.observations(history, {card})
    row = interventions.bind(event, rows)
    if not row or row["decision"] != interventions.REQUEST_DECISION:
        return None
    request, _ = interventions.validate_request(row["evidence"])
    repository, unit = _worker_scope(stream, card)
    repo = facade().get_repo(repository) if repository else None
    terms = guard.terms_digest(history, row["id"])
    if not request or not repo or not terms:
        raise StateUnknown("Cannot read the worker's request or Repository.", stream)
    brief = interventions.reply_brief(task[0], card, None, {"event": event, "rows": rows}, None, None, (repo["path"],))
    if brief["provenance"] != "structured":
        return None
    facts = recorded(dict(card_id=card, run_id=event["run_id"], block=event["id"], request_id=row["id"], key=brief["request_key"],
                          board=board_id(), board_mark=mark if mark is not None else board_mark(conn),
                          **({"recurrences": count} if count > 1 else {}),  # a first stop reads as it did before #980
                          slug=repo["slug"], repository=repo["repo"], unit=unit, terms=terms,
                          **{k: brief[k] for k in ("headline", "why", "options", "recommendation")}))
    return facts if worker_wait.proven(conn, history, stream, facts) else None


def _worker_scope(stream: str, card: str) -> tuple[str | None, str | None]:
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
    return (plan.origin.data["repository"], None) if plan.origin else (None, None)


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
        self.mark = f"Recorded as decision {decision.id}."
        from ..foundation.private_text import for_reader
        from .guards import restricted_scenario_names
        self.names = names = restricted_scenario_names(self.stream)
        self.label = for_reader(self.q.option(decision.data["option"])["label"], names)
        note = for_reader(decision.data["note"], names)
        headline = for_reader(self.facts["headline"], names)
        self.body = (f"Owner's answer: {self.label}\n\nQuestion: {headline}\n"
                     + (f"Note: {note}\n" if note else "") + self.mark)
        self.result: dict[str, Any] = {}

    def _comment(self, conn: sqlite3.Connection) -> int | None:
        """The answer on the Card, found by its decision: a later filter can show its words differently."""
        row = conn.execute("SELECT id FROM task_comments WHERE task_id=? AND author='owner' AND substr(body, -length(?))=?",
                           (self.card, self.mark, self.mark)).fetchone()
        return row[0] if row else None

    def _after_release(self) -> str:
        """Recover a committed release, never by looking at a later stop's event."""
        with open_board_ro() as conn, read_snapshot(conn):
            if board_id() == self.facts["board"] and continues_from(conn, self.facts["board_mark"]):
                wait = worker_wait.worker_wait(conn, self.stream, self.facts)
                board = worker_wait.board_facts(conn, wait)
                release = first_release(wait, board)
                if release and board["task"] and board["runs"] and self._comment(conn):
                    self.result = {"card_id": self.card, "event": release.event_id}
                    if (release.landing == "todo" and board["task"]["status"] == "todo"
                            and board["runs"][-1]["id"] == wait.run_id):
                        parent = conn.execute("SELECT 1 FROM task_links l JOIN tasks p ON p.id=l.parent_id "
                                              "WHERE l.child_id=? AND p.status NOT IN ('done','archived') LIMIT 1", (self.card,)).fetchone()
                        self.result["error"] = ("The Card is waiting for its parent Card to finish." if parent else
                                                "The Card is queued for Hermes to check readiness.")
                        return "wait"
                    return "done"
        self.result = {"error": "The Card no longer waits for this answer."}
        return "refused"

    def look(self) -> str:
        if self.names is None:  # the worker would get a mark in place of the answer
            self.result = {"error": "The folder with the hidden scenarios cannot be read. Check it. The answer is saved."}
            return "wait"
        live = worker_facts(self.stream, self.card, self.facts["board_mark"])
        if not live or not same_facts("worker_question", self.facts, live):
            return self._after_release()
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
                live = _read(conn, self.stream, self.card, f["board_mark"])
                if not live or not same_facts("worker_question", f, live):
                    raise guard.Refused("wait_changed")
                # Look under the board writer too: a crash can leave the comment but no release.
                comment = self._comment(conn) or add_comment(conn, self.card, "owner", self.body)
                wait = SavedWait(*board, self.stream, self.card, f["block"], f["run_id"], f["request_id"],
                                 f["terms"], comment, recurrences=f.get("recurrences", 1))
                if self._comment(conn) != comment or guard.wait_refusal(conn, wait):
                    raise guard.Refused("wait_changed")
        except guard.Refused:
            # Never run the board health check while holding its writer.
            return self.look()
        outcome = guard.resume_saved_wait(wait)
        if outcome.state == "released" and outcome.landing != "todo":
            self.result = {"card_id": self.card, "event": outcome.event_id}
            return "done"
        return self.look()

    def confirmed(self) -> None:
        from .driver import subscribe_starting_session

        if session := self.q.asked.data["session"]:
            subscribe_starting_session(self.stream, session, self.card)

    def told(self) -> str:
        return self.label + ": " + self.result.get("error", f"Card {self.card} is continuing.")
