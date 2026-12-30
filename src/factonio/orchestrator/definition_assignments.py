"""Issue, deliver and check the role inputs of a typed plan (Domain Operations). `verification.definition.assignment` decides
what they prove. No online spawn, gate or verdict uses them yet.

`prepare_assignment` checks the plan and stores the role's document before any Card exists. The new Card carries its
``stamp`` and is created with its ``fence``, which checks everything again inside the creating transaction and then stores the
receipt: a Card without one was never assigned. `deliver_assignment` hands the exact bytes to the Card's active run and records
that. `credit_assignment` is what a later step asks before it relies on that run.
"""

from __future__ import annotations

import contextlib
import sqlite3
import uuid
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Union

from ..foundation.store_kanban import WORKSTREAM_SELECT, board_file, board_txn, open_board, open_board_ro, read_snapshot
from ..metrics.kpi import card_expected_head
from ..verification.definition import (
    AMBIGUOUS, MISSING, STALE, Admission, Assignment, CardFacts, CheckedResult, EvidenceRefused, Request, Terms, check_card,
    check_consumption, check_current, check_finished, check_request, check_running, consumption, decode_assignment,
    encode_assignment, issue_terms, role_view, stamp_line, stamped_terms,
)
from ..verification.panel import parse_unit_slug
from ..verification.panel_parts.stamps import REPO_LINE_RE, card_header_block, classify_phase
from ..verification.plan_review import APPROVED, AUTO, Plan, plan_state, standing_choice
from .definition_submissions import (
    Observed, evidence_reads, observe, observe_current, read_receipt, read_version, version_file, write_receipt,
)
from .run_documents import board_file_id, store_version


def _admission(seen: Observed, result: CheckedResult) -> Admission:
    """Why new work on ``result`` may start now: `plan_review` decides, on this exact version."""
    results = seen.results
    plan = Plan(results.target, results.producer, checkpoint=results.checkpoint, submitted=result.submission.version)
    state, standing = plan_state(plan), standing_choice(plan)
    if state == AUTO:
        return Admission(AUTO, None, None)
    if state != APPROVED or standing is None:
        raise EvidenceRefused(MISSING, "the owner has not approved this exact plan, so no work on it is issued.")
    return Admission(results.checkpoint.policy, standing.row_id, results.checkpoint.period)


def _card(conn: sqlite3.Connection, card_id: str) -> tuple[Mapping[str, Any], CardFacts]:
    """The board row of ``card_id`` and the facts an assignment is checked against."""
    cursor = conn.execute(f"SELECT id, title, body, skills, status, current_run_id, {WORKSTREAM_SELECT} FROM tasks WHERE id = ?",
                          (card_id,))
    found = cursor.fetchone()
    if found is None:
        raise EvidenceRefused(MISSING, "the board has no such Card.")
    row = dict(zip([column[0] for column in cursor.description], found, strict=True))
    header = card_header_block(row["body"])
    repo = REPO_LINE_RE.search(header)
    parents = frozenset(str(link[0]) for link in conn.execute("SELECT parent_id FROM task_links WHERE child_id = ?", (card_id,)))
    return row, CardFacts(board_file_id(board_file(conn) or ""), card_id, str(row["workstream"]), repo.group(1).lower() if repo else "", classify_phase(row),
                          parse_unit_slug(row["body"]), card_expected_head(row), parents, stamped_terms(header))


@dataclass(frozen=True)
class PreparedAssignment:
    """What a new Card carries: the header line ``stamp`` and the ``view`` its role reads."""

    terms: Terms
    view: Path

    @property
    def stamp(self) -> str:
        return stamp_line(self.terms)

    def fence(self, conn: Any, card_id: str) -> None:
        """`create_workstream_task`'s ``fence``: refuses the Card, and rolls it back, unless the plan, its admission and the
        new Card itself are still what was prepared."""
        with evidence_reads():
            assignment = Assignment(self.terms, card_id)
            check_card(assignment, _card(conn, card_id)[1])
            seen, result = observe_current(self.terms.workstream)
            check_current(assignment, result)
            if _admission(seen, result) != self.terms.admission:
                raise EvidenceRefused(STALE, "the approval of this plan changed meanwhile. No Card was created.")
            read_version(self.terms.workstream, self.terms.view_sha256)
            write_receipt(self.terms.workstream, self.terms.id, encode_assignment(assignment))


def prepare_assignment(workstream: str, request: Request) -> PreparedAssignment:
    """Prepare ``request`` on the current plan of ``workstream``. The caller holds `kanban_spawn_lock` and
    `plan_approval_lock` until its Card exists, as for every admission. Nothing is assigned until then."""
    with evidence_reads():
        seen, result = observe_current(workstream)
        terms = issue_terms(result, _admission(seen, result), request, uuid.uuid4().hex)
        view = version_file(workstream, terms.view_sha256)
        store_version(view, role_view(result.definition, request.role, request.delivery).encode("utf-8"))
        return PreparedAssignment(terms, view)


@dataclass(frozen=True)
class _Issued:
    assignment: Assignment
    row: Mapping[str, Any]
    runs: list[tuple[int, Optional[str]]]
    view: bytes


def _recorded(seen: Observed, card: CardFacts) -> Assignment:
    """The assignment ``card`` names and was issued, whatever is current now."""
    if card.terms_id is None:
        raise EvidenceRefused(MISSING, "the Card names no assignment.")
    if sum(stamped_terms(card_header_block(row.get("body"))) == card.terms_id for row in seen.facts.cards) > 1:
        raise EvidenceRefused(AMBIGUOUS, "several Cards name this assignment.")
    assignment = decode_assignment(read_receipt(card.workstream, card.terms_id), card.terms_id)
    check_card(assignment, card)
    return assignment


def _read_card(card_id: str) -> tuple[Mapping[str, Any], CardFacts, list[tuple[int, Optional[str]]]]:
    with open_board_ro() as conn, read_snapshot(conn):
        row, card = _card(conn, card_id)
        runs = [(int(run[0]), run[1]) for run in conn.execute("SELECT id, outcome FROM task_runs WHERE task_id = ?", (card_id,))]
    return row, card, runs


def _assigned(card: CardFacts) -> Assignment:
    """The assignment of ``card``, when it is on the current plan."""
    seen, result = observe_current(card.workstream)
    assignment = _recorded(seen, card)
    check_current(assignment, result)
    return assignment


def _issued(card_id: str) -> _Issued:
    row, card, runs = _read_card(card_id)
    assignment = _assigned(card)
    return _Issued(assignment, row, runs, read_version(card.workstream, assignment.terms.view_sha256))


def verify_assignment(card_id: str, request: Request) -> Assignment:
    """The assignment of ``card_id``, when it is for exactly ``request`` on the current plan and its bytes are intact."""
    with evidence_reads():
        assignment = _issued(card_id).assignment
        check_request(assignment, request)
        return assignment


@contextlib.contextmanager
def _still_assigned(assignment: Assignment, run_id: int) -> Iterator[None]:
    """``assignment`` is current and ``run_id`` is active on its Card, and both stay so inside: a completion, a new Define
    Card and any change of one need the same board write lock, so each is committed before this check or after the block."""
    recorded = False
    try:
        with open_board() as conn, board_txn(conn):
            row, card = _card(conn, assignment.card_id)
            check_running(row["status"], row["current_run_id"], run_id)
            if _assigned(card) != assignment:
                raise EvidenceRefused(STALE, "the Card names another assignment than the one that was read.")
            yield
            recorded = True
    except (sqlite3.Error, OSError):
        if not recorded:  # else only the lock's release failed: the board has nothing to commit and the receipt stands
            raise


def deliver_assignment(card_id: str, run_id: int) -> tuple[Assignment, bytes]:
    """The assignment of ``card_id`` and its exact document, for its active run ``run_id``, which is recorded as having
    received them. The same run may ask again; no other run gains anything from its receipt. Everything is checked again
    where the receipt is written, and a refusal leaves no receipt that was not there before."""
    with evidence_reads():
        issued = _issued(card_id)
        check_running(issued.row["status"], issued.row["current_run_id"], run_id)
        assignment = issued.assignment
        write_receipt(assignment.terms.workstream, f"{assignment.id}.{run_id}", consumption(assignment, run_id),
                      _still_assigned(assignment, run_id))
        return assignment, issued.view


def credit_assignment(card_id: str, run_id: int, request: Request) -> Assignment:
    """The assignment that the run ``run_id`` received and then completed ``card_id`` with, when it is still for exactly
    ``request`` on the current plan. It says nothing about the quality of the result."""
    with evidence_reads():
        issued = _issued(card_id)
        check_finished(str(issued.row["status"]), issued.runs, run_id)
        assignment = issued.assignment
        check_request(assignment, request)
        check_consumption(read_receipt(assignment.terms.workstream, f"{assignment.id}.{run_id}"), assignment, run_id)
        return assignment


@dataclass(frozen=True)
class PastAssignment:
    """What ``card_id`` was given and which runs received it, as history: it permits nothing."""

    card_id: str
    assignment: Union[Assignment, str]  # or the reason there is none to show
    received: dict[int, Optional[str]]  # each run of the Card, with the reason when it did not provably receive it


def assignment_history(card_id: str) -> PastAssignment:
    """The recorded assignment of ``card_id``, also when its plan was replaced since. It writes nothing."""
    with evidence_reads():
        _, card, runs = _read_card(card_id)
        try:
            assignment = _recorded(observe(card.workstream), card)
        except EvidenceRefused as exc:
            return PastAssignment(card_id, exc.reason, {run_id: exc.reason for run_id, _ in runs})
        return PastAssignment(card_id, assignment, {run_id: _gap(assignment, run_id) for run_id, _ in runs})


def _gap(assignment: Assignment, run_id: int) -> Optional[str]:
    try:
        check_consumption(read_receipt(assignment.terms.workstream, f"{assignment.id}.{run_id}"), assignment, run_id)
    except EvidenceRefused as exc:
        return exc.reason
    return None
