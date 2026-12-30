"""Which obligations one Card was given, and which run received them: the receipts that bind a role's exact view of one
submission to one Card, and to the run that consumed it.

The Card names its `Terms` in its own header, so the terms exist before the Card and the stored receipt adds the Card they
were issued to. The same bytes may serve many assignments. Only the receipt says whose they are, so equal text under another
version, Unit, role or target is refused.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any, Optional, Union

from .model import Definition
from .submission import (
    FOREIGN, MISSING, STALE, CheckedResult, EvidenceRefused, damaged, decode_receipt, encode_receipt, is_digest, is_name,
    receipt_id,
)
from .views import applicable_criteria, combined_acceptance_view, specification_view

TERMS, ASSIGNMENT, CONSUMPTION = "definition-terms", "definition-assignment", "definition-consumption"
_STAMP = "- Definition assignment: `"
_AUTO = "auto"  # the one policy that needs no owner's approval


class Role(Enum):
    """The Phase of the Card (`panel_parts.stamps.classify_phase`)."""

    BUILD = "build"
    CODE = "verify-code"
    BEHAVIOR = "verify-behavior"


@dataclass(frozen=True)
class UnitDelivery:
    unit: str


@dataclass(frozen=True)
class CombinedDelivery:
    """The one delivery that combines exactly these Units. It is always declared, never read from a missing Unit."""

    units: frozenset[str]


Delivery = Union[UnitDelivery, CombinedDelivery]


@dataclass(frozen=True)
class Admission:
    """Why the work may start: the policy and, unless it needs none, the owner's approval in its enabling period."""

    policy: str
    decision_id: Optional[str]
    period: Optional[str]


@dataclass(frozen=True)
class Subject:
    """What the work is done on. A Build has no ``head`` or ``round`` to judge until it delivers one."""

    target: str
    stage: str
    base: str
    head: Optional[str]
    round: Optional[str]
    parents: frozenset[str]


@dataclass(frozen=True)
class Request:
    """The work somebody is about to issue or rely on."""

    role: Role
    delivery: Delivery
    subject: Subject


@dataclass(frozen=True)
class Terms:
    issue: str  # unique, so two Cards with equal work never share an assignment
    version: str
    board: str
    repository: str
    workstream: str
    admission: Admission
    request: Request
    criteria: tuple[str, ...]
    view_sha256: str

    @property
    def id(self) -> str:
        return receipt_id(TERMS, encode_receipt(TERMS, _terms_fields(self)))


@dataclass(frozen=True)
class Assignment:
    terms: Terms
    card_id: str

    @property
    def id(self) -> str:
        return receipt_id(ASSIGNMENT, encode_assignment(self))


@dataclass(frozen=True)
class Consumption:
    """The run that received the exact bytes of an assignment."""

    assignment_id: str
    card_id: str
    run_id: int
    view_sha256: str


@dataclass(frozen=True)
class CardFacts:
    """What the board says about a Card."""

    board: str
    card_id: str
    workstream: str
    repository: str
    phase: str
    unit: Optional[str]
    head: Optional[str]
    parents: frozenset[str]
    terms_id: Optional[str]  # `stamped_terms`


def delivered_units(delivery: Delivery) -> frozenset[str]:
    return frozenset({delivery.unit}) if isinstance(delivery, UnitDelivery) else delivery.units


def role_view(definition: Definition, role: Role, delivery: Delivery) -> str:
    """The document ``role`` receives: the whole private plan to build or review code, only the public contract of the
    delivery to check behavior."""
    if role is Role.BEHAVIOR:
        return combined_acceptance_view(definition, delivered_units(delivery))
    return specification_view(definition)


def _complete(request: Request) -> bool:
    subject, checks = request.subject, request.role is not Role.BUILD
    optional = (subject.head, subject.round)
    return all(map(is_name, (subject.target, subject.stage, subject.base, *delivered_units(request.delivery), *subject.parents))) \
        and all(is_name(value) or value is None and not checks for value in optional) \
        and (bool(subject.parents) or not checks)


def _admitted(admission: Admission) -> bool:
    approval = (admission.decision_id, admission.period)
    return approval == (None, None) if admission.policy == _AUTO else all(map(is_name, (admission.policy, *approval)))


def issue_terms(result: CheckedResult, admission: Admission, request: Request, issue: str) -> Terms:
    """The terms of new work on ``result``: which criteria apply and which exact document the role gets."""
    if not _admitted(admission) or not _complete(request) or not is_name(issue):
        raise EvidenceRefused(MISSING, "the admission or what the work is done on is not fully known.")
    origin = result.submission.origin
    criteria = applicable_criteria(result.definition, delivered_units(request.delivery))
    view = role_view(result.definition, request.role, request.delivery).encode("utf-8")
    return Terms(issue, result.submission.version, origin.board, origin.repository, origin.workstream, admission, request,
                 tuple(c.id for c in criteria), hashlib.sha256(view).hexdigest())


def stamp_line(terms: Terms) -> str:
    """The header line by which a Card names its terms."""
    return f"{_STAMP}{terms.id}`\n"


def stamped_terms(header: str) -> Optional[str]:
    """The terms a Card's trusted ``header`` names; ``None`` without exactly one well-formed line."""
    lines = [line for line in header.split("\n") if line.startswith(_STAMP)]
    found = lines[0][len(_STAMP):-1] if len(lines) == 1 and lines[0].endswith("`") else None
    return found if is_digest(found) else None


def _terms_fields(terms: Terms) -> dict[str, Any]:
    subject, delivery = terms.request.subject, terms.request.delivery
    return {**asdict(terms), "criteria": list(terms.criteria), "request": {
        "role": terms.request.role.value, "subject": {**asdict(subject), "parents": sorted(subject.parents)},
        "delivery": {"unit": delivery.unit} if isinstance(delivery, UnitDelivery) else {"combined": sorted(delivery.units)}}}


def encode_assignment(assignment: Assignment) -> bytes:
    return encode_receipt(ASSIGNMENT, {"terms": _terms_fields(assignment.terms), "card_id": assignment.card_id})


def _request(fields: dict[str, Any]) -> Request:
    delivery, subject = fields["delivery"], fields["subject"]
    return Request(Role(fields["role"]),
                   CombinedDelivery(frozenset(delivery["combined"])) if "combined" in delivery else UnitDelivery(delivery["unit"]),
                   Subject(**{**subject, "parents": frozenset(subject["parents"])}))


def decode_assignment(raw: Optional[bytes], terms_id: str) -> Assignment:
    """The assignment whose Card names ``terms_id``, from its stored receipt; `EvidenceRefused` for anything else."""
    fields = decode_receipt(ASSIGNMENT, raw)
    try:
        held = fields["terms"]
        terms = Terms(**{**held, "criteria": tuple(held["criteria"]), "admission": Admission(**held["admission"]),
                         "request": _request(held["request"])})
        assignment = Assignment(terms, fields["card_id"])
        same = encode_assignment(assignment) == raw and terms.id == terms_id
    except (KeyError, TypeError, ValueError):
        same = False
    if not same or not is_name(assignment.card_id):
        damaged()
    return assignment


def check_card(assignment: Assignment, card: CardFacts) -> None:
    """Refuse unless ``card`` is the one these terms were issued to and is still that work."""
    terms, request = assignment.terms, assignment.terms.request
    unit = request.delivery.unit if isinstance(request.delivery, UnitDelivery) else None
    head = card.head if request.role is Role.BUILD else request.subject.head  # a Build Card names no head to judge
    issued = CardFacts(terms.board, assignment.card_id, terms.workstream, terms.repository.lower(), request.role.value, unit, head,
                       card.parents, terms.id)
    if card != issued or not request.subject.parents <= card.parents:
        raise EvidenceRefused(FOREIGN, "the assignment was issued to another Card or for other work.")


def check_current(assignment: Assignment, result: CheckedResult) -> None:
    """Refuse unless ``result``, the current plan, is the one assigned and still gives this role exactly this view."""
    terms = assignment.terms
    if terms.version != result.submission.version:
        raise EvidenceRefused(STALE, "the plan was replaced after this assignment. The work needs a new one.")
    if issue_terms(result, terms.admission, terms.request, terms.issue) != terms:
        damaged()


def check_request(assignment: Assignment, request: Request) -> None:
    """Refuse unless the assignment is for exactly the role, delivery and subject somebody relies on it for."""
    if assignment.terms.request != request:
        raise EvidenceRefused(FOREIGN, "the assignment is for another role, Unit or subject.")


def consumption(assignment: Assignment, run_id: int) -> bytes:
    """The receipt that the run ``run_id`` of the assigned Card received the assigned bytes."""
    return encode_receipt(CONSUMPTION, asdict(Consumption(assignment.id, assignment.card_id, run_id,
                                                          assignment.terms.view_sha256)))


def check_consumption(raw: Optional[bytes], assignment: Assignment, run_id: int) -> None:
    """Refuse unless ``raw`` is the receipt of exactly this run for exactly this assignment."""
    decode_receipt(CONSUMPTION, raw)
    if raw != consumption(assignment, run_id):
        raise EvidenceRefused(FOREIGN, "another run or another assignment received those bytes.")


def check_finished(status: str, runs: Sequence[tuple[int, Optional[str]]], run_id: int) -> None:
    """Refuse unless ``run_id`` is the last of the Card's ``runs`` (``(id, outcome)``) and completed it."""
    if status not in ("done", "archived") or max(runs, default=None, key=lambda run: run[0]) != (run_id, "completed"):
        raise EvidenceRefused(FOREIGN, "that run is not the one that completed the Card.")
