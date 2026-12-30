"""Plan review (Pure Core): which Define result of a Workstream is current, the identity of the exact public documents
it delivered, and their inert display.

Only the newest canonical Define producer counts: an ordinary Define Card, a Define amendment or a Define Arena's
judge. Arena candidates and investigations never do. An unfinished, unproven or ambiguous newest producer makes the plan
``not_ready``; an older result never stands in for it. ``plan_version`` binds the board, Repository, Workstream, producing
Card and run and the SHA-256 (or explicit absence) of each document, so any other bytes or run is another version.

The checkpoint: under plan approval ``ask`` a Design or Build needs the owner's newest ``plan_decision`` on the
Workstream to be ``approve`` for exactly the current version and the current enabling period. Any newer owner choice,
version or period makes the plan wait again; ``auto`` never waits. The setting and the rows are facts the caller read.

Design stays its own decision (`due_design`): a Build of an approved plan whose Design is due also needs the newest
Design Card, made for exactly this version, completed and, under Design approval ``ask``, approved on that Card. Its
content is only what lies in that Card's own directory, named by a key in its header (`design_key`).

A ``request-changes`` choice closes its version to approval for good. Its delivery is one Define Card stamped with the
decision (`revision_stamp`), due while that choice stands and every recorded pin still matches (`request_due`).
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional, Sequence, TypeVar, Union

from ..foundation.vocabulary import (
    DESIGN_DECISION_CHOICES, INVISIBLE_CODE_POINTS, PLAN_APPROVAL_POLICIES, PLAN_DECISION, SPEC_MODES, barrier_text,
    is_utf8_text,
)
from .decision_host import ALLOWED, Terms, Verdict, intent_digest, terms_digest
from .panel_parts.stamps import ARENA_TAG_RE

NOT_READY = "not_ready"
AWAITING, HELD, APPROVED, AUTO = "awaiting", "held", "approved", "auto"
CHANGES_REQUESTED = "changes_requested"
ASK = "ask"
APPROVE, HOLD, REQUEST_CHANGES = "approve", "hold", "request-changes"
CHOICE_STATES: Mapping[str, str] = {APPROVE: APPROVED, HOLD: HELD, REQUEST_CHANGES: CHANGES_REQUESTED}
FEEDBACK_MAX_CHARS = 4000
DECISION_SCHEMA = 1
SPEC_NAME, ACCEPTANCE_NAME = "spec.md", "acceptance.md"
DEFINE, SYNTHESIS, CANDIDATE, INVESTIGATION = "define", "synthesis", "candidate", "investigation"
# Trail rows that name the Card they spawned as a canonical Define producer, by producer kind.
ORIGIN_KINDS: Mapping[str, str] = {"start_workstream": DEFINE, "spawn_amendment": DEFINE, "spawn_revision": DEFINE,
                                   "spawn_arena": SYNTHESIS, "spawn_arena_judge": SYNTHESIS}
_MODE_STAMP_RE = re.compile(r"^[ \t]*- (?:Workstream )?Mode:(.*)$", re.MULTILINE | re.IGNORECASE)  # in any spelling
_SETTLED = ("done", "archived")
DESIGNS_DIR = "designs"
_DESIGN_KEY_RE = re.compile(
    rf"^- (?:Design output|Canonical design output|Approved Design) directory: `[^`\n]*/{DESIGNS_DIR}/([0-9a-f]{{12}})`",
    re.MULTILINE)
_PLAN_LINE_RE = re.compile(r"^- Approved plan: version `([0-9a-f]{64})`", re.MULTILINE)


class PlanRefused(Exception):
    """The plan cannot be inspected; the message is a fixed public sentence, safe to show anywhere."""


class PlanNotFound(PlanRefused):
    """The Repository or the Workstream is unknown."""


class PlanUnavailable(PlanRefused):
    """A store, setting or file the answer rests on could not be read or written, so the outcome is unknown."""


@dataclass(frozen=True)
class DefineFacts:
    """One Define-phase Card of the Workstream."""

    card_id: str
    status: str
    kind: str
    arena_id: Optional[str]
    runs: tuple[tuple[int, Optional[str]], ...]  # ``(run id, outcome)``
    decision_id: Optional[str] = field(default=None, kw_only=True)  # the owner's request this Card delivers (`revision_decision`)

    @property
    def last_run(self) -> tuple[int, Optional[str]]:
        return max(self.runs, key=lambda run: run[0], default=(0, None))


@dataclass(frozen=True)
class DesignFacts(DefineFacts):
    """One Design-phase Card of the Workstream; its ``kind`` is `CANDIDATE` for an Arena candidate."""

    version: Optional[str]  # the approved plan its header names (`plan_line`)
    follows_define: bool  # created after the Define Card that produced the current plan
    key: Optional[str]  # its own directory (`design_key`); None: it was given the shared one

    @property
    def withdrawn(self) -> bool:
        return self.status == "archived" and (self.kind == CANDIDATE or self.last_run[1] != "completed")


AnyFacts = TypeVar("AnyFacts", bound=DefineFacts)


@dataclass(frozen=True)
class Producer:
    card_id: str
    run_id: int
    kind: str  # `DEFINE` or `SYNTHESIS`


@dataclass(frozen=True)
class Revision:
    """The unfinished Define Card that delivers the owner's request ``decision_id``."""

    card_id: str
    decision_id: str


@dataclass(frozen=True)
class NotReady:
    """Why no version can be reviewed, and what to do: a fixed public sentence, never document or Card text."""

    next_step: str
    revision: Optional[Revision] = None


@dataclass(frozen=True)
class Target:
    board: str  # identity only: part of the version, never displayed
    repository: str
    workstream: str


@dataclass(frozen=True)
class Document:
    name: str
    text: Optional[str]  # None: the producer delivered none

    @property
    def sha256(self) -> Optional[str]:
        return None if self.text is None else hashlib.sha256(self.text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class OwnerChoice:
    """One owner ``plan_decision`` row; fields it does not hold as text read as ``""`` and match nothing."""

    row_id: str
    choice: str
    version: str
    period: str
    card_id: str = ""
    evidence: Mapping[str, Any] = field(default_factory=dict)

    @property
    def why(self) -> Optional[str]:
        """The feedback of a request for changes, ``None`` for any other choice."""
        inputs = self.evidence.get("inputs")
        why = inputs.get("why") if isinstance(inputs, Mapping) else None
        return why if isinstance(why, str) else None


@dataclass(frozen=True)
class Checkpoint:
    """The plan approval setting and every owner choice on the Workstream, oldest first."""

    policy: str = AUTO
    period: Optional[str] = None
    choices: tuple[OwnerChoice, ...] = ()


@dataclass(frozen=True)
class Plan:
    """One Workstream's current plan: ``result`` is its producer, or why none can be reviewed. ``places`` maps the host
    directories a display shortens to their labels."""

    target: Target
    result: Union[Producer, NotReady]
    documents: tuple[Document, ...] = ()
    places: Mapping[str, str] = field(default_factory=dict)
    checkpoint: Checkpoint = Checkpoint()
    submitted: Optional[str] = None  # the version of a typed result (`definition.submission`), which binds more than these

    @property
    def version(self) -> Optional[str]:
        if self.submitted is not None and isinstance(self.result, Producer):
            return self.submitted
        return None if isinstance(self.result, NotReady) else plan_version(self.target, self.result, self.documents)


def define_kind(header: str, mode: str) -> tuple[str, Optional[str]]:
    """``(kind, arena id)`` of a Define Card from its trusted ``header`` and Workstream mode. An Arena Card that is no
    candidate reads as a synthesis, which must then prove its origin."""
    arena = ARENA_TAG_RE.search(header)
    if arena is not None:
        return CANDIDATE if arena.group(2) == "candidate" else SYNTHESIS, arena.group(1)
    return INVESTIGATION if mode == "investigate" else DEFINE, None


def proven_producers(rows: Iterable[Mapping[str, Any]], repo_slug: str) -> frozenset[tuple[str, str]]:
    """``(card id, kind)`` of every Card a system Trail row records as spawned for ``repo_slug`` (`ORIGIN_KINDS`)."""
    return frozenset(producer_origins(rows, repo_slug))


def producer_origins(rows: Iterable[Mapping[str, Any]], repo_slug: str) -> dict[tuple[str, str], list[str]]:
    """The ids of the rows behind each of the `proven_producers`."""
    found: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        producer = _spawned_producer(row)
        if producer is not None and row.get("repo_slug") == repo_slug:
            found.setdefault(producer, []).append(str(row.get("id")))
    return found


def proven_mode(rows: Sequence[Mapping[str, Any]], repo_slug: str, issuance: str, header: str) -> str:
    """The Workstream Mode in which the row ``issuance`` of ``rows`` (append order) issued its Card, ``""`` when that is not
    proven or a mode stamp of the Card's trusted ``header`` says otherwise. The row of an amendment states no mode: the
    newest start recorded before it governs, and nothing older stands in for one that is unclear."""
    at = next(i for i, row in enumerate(rows) if str(row.get("id")) == issuance)
    evidence = _evidence(rows[at])
    if rows[at].get("decision") == "spawn_amendment" and "reason" in evidence and "mode" not in evidence:
        earlier = rows[:at]
        start: Mapping[str, Any] = next((row for row in reversed(earlier) if row.get("decision") == "start_workstream"), {})
        producer = _spawned_producer(start)
        if producer is None or start.get("repo_slug") != repo_slug or len(producer_origins(earlier, repo_slug)[producer]) != 1:
            return ""
        evidence = _evidence(start)
    mode = evidence.get("mode")
    stated = {stamp.strip() for stamp in _MODE_STAMP_RE.findall(header)}
    return str(mode) if mode in SPEC_MODES and stated == {f"`{mode}`"} else ""


def _evidence(row: Mapping[str, Any]) -> Mapping[str, Any]:
    evidence = row.get("evidence")
    return evidence if isinstance(evidence, Mapping) else {}


def _spawned_producer(row: Mapping[str, Any]) -> Optional[tuple[str, str]]:
    kind = ORIGIN_KINDS.get(str(row.get("decision")))
    if kind is None or row.get("result") != "spawned":
        return None
    evidence = row.get("evidence")
    card = evidence.get("judge_task_id") if row["decision"] == "spawn_arena" and isinstance(evidence, Mapping) \
        else row.get("card_id")
    return (card, kind) if isinstance(card, str) and card else None


def unread_producers(rows: Iterable[Mapping[str, Any]], cards: Sequence[DefineFacts]) -> tuple[str, ...]:
    """The Cards a Workstream's ``rows`` (append order) record as spawned to deliver its plan that ``cards`` lacks or holds
    as another kind. Until each is read, which result is current, or whether there was an earlier one, is unknown. The
    candidates of an Arena count while no later producer is recorded: they alone show that it still waits for its judge."""
    recorded: list[tuple[str, str]] = []
    waiting: list[tuple[str, str]] = []
    for row in rows:
        declared = _evidence(row)
        if row.get("phase") != "define" or declared.get("mode") == "investigate":
            continue  # a direct Build, a Design or a report delivers no plan
        producer = _spawned_producer(row)
        if producer is not None:
            recorded, waiting = [*recorded, producer], []
        elif row.get("decision") == "spawn_arena" and row.get("result") == "spawned":
            waiting += [(str(card), CANDIDATE) for card in declared.get("candidate_task_ids") or ()]
    read = {(card.card_id, card.kind) for card in cards}
    return tuple(dict.fromkeys(card_id for card_id, kind in (*recorded, *waiting) if (card_id, kind) not in read))


def _unjudged_arena(newer: Sequence[DefineFacts]) -> bool:
    """Whether a live Define Arena among the Cards ``newer`` than every producer still waits for its judge Card: its
    synthesis will replace the canonical Specification."""
    return any(card.kind == CANDIDATE and card.status != "archived" for card in newer)


_REDEFINE = "Finish it, or ask the Workstream's driving session for a new Define result, then check the status again."
_NO_PRODUCER = "No Define result exists for this Workstream; only a completed Define can be reviewed."
_REPORT_ONLY = "This Workstream is a report-only investigation; it has no Specification to review."
_ARENA_OPEN = "A Define Arena has not been judged yet; wait for its synthesis, then check the status again."


def _results(cards: Sequence[AnyFacts]) -> tuple[list[AnyFacts], bool]:
    """The Cards that deliver a result, oldest first, and whether a newer Arena still waits for its judge."""
    made = [i for i, card in enumerate(cards) if card.kind in (DEFINE, SYNTHESIS)]
    return [cards[i] for i in made], _unjudged_arena(cards[made[-1] + 1:] if made else cards)


def _completed(card: DefineFacts) -> bool:
    return card.status in _SETTLED and card.last_run[1] == "completed"


def current_producer(cards: Sequence[DefineFacts], proven: frozenset[tuple[str, str]]) -> Union[Producer, NotReady]:
    """The one Card and run whose documents are the Workstream's current plan, from its Define ``cards`` (oldest
    first)."""
    producers, unjudged = _results(cards)
    if unjudged:
        return NotReady(_ARENA_OPEN)
    if not producers:
        return NotReady(_REPORT_ONLY if cards and cards[-1].kind == INVESTIGATION else _NO_PRODUCER)
    newest = producers[-1]
    run_id = newest.last_run[0]
    if not _completed(newest):
        if newest.decision_id is not None and (newest.card_id, newest.kind) in proven:
            return NotReady(f"Define Card {newest.card_id} revises this plan as the owner requested (decision "
                            f"{newest.decision_id}) and has not completed. {_REDEFINE}",
                            Revision(newest.card_id, newest.decision_id))
        return NotReady(f"The newest Define Card {newest.card_id} has not completed. {_REDEFINE}")
    for older in producers[:-1]:
        if older.status not in (*_SETTLED, "blocked") or older.last_run[0] > run_id:
            return NotReady(f"The earlier Define Card {older.card_id} is open or ran again after {newest.card_id}, so "
                            f"which result is current is ambiguous. {_REDEFINE}")
    if (newest.card_id, newest.kind) not in proven:
        return NotReady(f"The Decision Trail does not record Factonio creating Define Card {newest.card_id}, so its "
                        "origin cannot be verified. Ask the Workstream's driving session for a new Define result.")
    return Producer(newest.card_id, run_id, newest.kind)


def authorship_failure(name: str, written_ns: int, run_started_at: Any, kind: str) -> Optional[str]:
    """Why the producing run is not shown to have written the document last written at ``written_ns``, or ``None``. The
    board keeps a run's start in whole seconds, so only a write after that whole second is provably the run's: one
    within it may be an earlier Define's."""
    result = "the Arena's synthesis" if kind == SYNTHESIS else "the Define run that completed"
    if not isinstance(run_started_at, int) or run_started_at <= 0:
        return f"{name} cannot be dated against {result}, whose start is not recorded"
    written = written_ns // 1_000_000_000
    if written < run_started_at:
        return f"{name} is older than {result}"
    if written == run_started_at:
        return f"{name} is not shown to be written by {result}: it dates from the second that run started"
    return None


def plan_version(target: Target, producer: Producer, documents: Sequence[Document]) -> str:
    """The opaque version of one exact plan."""
    raw = json.dumps(["factonio-plan", 1, target.board, target.repository, target.workstream, producer.card_id,
                      producer.run_id, [[d.name, d.sha256] for d in documents]], separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# The surface each owner actor confirms on: a recorded choice counts only as this exact pair.
CLI, DESKTOP = "cli", "desktop"
OWNER_SURFACES: Mapping[str, str] = {CLI: CLI, "human": DESKTOP}
SURFACE_ACTORS: Mapping[str, str] = {surface: actor for actor, surface in OWNER_SURFACES.items()}


def _desktop_bound(evidence: Mapping[str, Any], target: Optional[Target]) -> bool:
    """Whether ``evidence`` is one confirmed Desktop choice on ``target``: its recorded digests are exactly those of
    the version, period, documents, choice and feedback it names."""
    choice, inputs, documents = (evidence.get(key) for key in ("choice", "inputs", "documents"))
    if target is None or evidence.get("surface") != DESKTOP or not isinstance(choice, str) or choice not in CHOICE_STATES \
            or type(evidence.get("generation")) is not int or not isinstance(inputs, Mapping) \
            or not isinstance(documents, Mapping):
        return False
    digest = _choice_digest(target, choice, evidence.get("version"), evidence.get("period"), documents)
    terms = Terms(_request_id(target), evidence["generation"], digest, choice, inputs, DESKTOP)
    return (evidence.get("terms_digest"), evidence.get("intent")) == (digest, intent_digest(terms))


def _unrelated_note(actor: Any, evidence: Any) -> bool:
    """A readable human row that claims no confirmation at all: it neither decides nor hides an earlier choice."""
    return actor == "human" and isinstance(evidence, Mapping) and evidence.get("schema") == DECISION_SCHEMA \
        and "surface" not in evidence and "intent" not in evidence


def _owner_evidence(actor: str, raw: Any, target: Optional[Target]) -> Mapping[str, Any]:
    """The evidence of one owner row, ``{}`` when it is unreadable or not bound to its actor's own surface."""
    if not isinstance(raw, Mapping) or raw.get("schema") != DECISION_SCHEMA:
        return {}
    if actor == CLI:
        return raw if raw.get("surface", CLI) == CLI else {}
    return raw if _desktop_bound(raw, target) else {}


def owner_choices(rows: Iterable[Mapping[str, Any]], repo_slug: str, target: Optional[Target] = None
                  ) -> tuple[OwnerChoice, ...]:
    """The choices the owner recorded for ``repo_slug``, in the append order of ``rows``: from the CLI, or from Desktop
    when bound to ``target`` (`_desktop_bound`). An owner row with unreadable or unbound evidence still counts as the
    newest choice, so nothing older revives behind it."""
    found = []
    for row in rows:
        actor, raw = row.get("actor"), row.get("evidence")
        if (row.get("decision"), row.get("phase"), row.get("repo_slug")) != (PLAN_DECISION, "define", repo_slug) \
                or actor not in OWNER_SURFACES or _unrelated_note(actor, raw):
            continue
        evidence = _owner_evidence(str(actor), raw, target)
        choice, version, period = (str(evidence.get(key) or "") for key in ("choice", "version", "period"))
        found.append(OwnerChoice(str(row["id"]), choice, version, period, str(row.get("card_id") or ""), evidence))
    return tuple(found)


def standing_choice(plan: Plan) -> Optional[OwnerChoice]:
    """The newest owner choice, when it is about exactly this version in this enabling period."""
    checkpoint = plan.checkpoint
    newest = checkpoint.choices[-1] if checkpoint.choices else None
    current = newest is not None and checkpoint.period is not None and \
        (newest.version, newest.period) == (plan.version, checkpoint.period)
    return newest if current else None


def requested_changes(plan: Plan) -> Optional[OwnerChoice]:
    """The owner's newest request to change exactly this version, whatever was chosen or set since: it stays closed to
    approval."""
    return next((c for c in reversed(plan.checkpoint.choices)
                 if c.choice == REQUEST_CHANGES and c.version == plan.version), None)


def standing_request(plan: Plan) -> Optional[OwnerChoice]:
    """`requested_changes` while it is also the standing choice, so its delivery may still be due."""
    standing = standing_choice(plan)
    return standing if standing is not None and standing.choice == REQUEST_CHANGES else None


def plan_state(plan: Plan) -> str:
    if isinstance(plan.result, NotReady):
        return NOT_READY
    if plan.checkpoint.policy == AUTO:
        return AUTO
    if requested_changes(plan) is not None:
        return CHANGES_REQUESTED
    standing = standing_choice(plan)
    return AWAITING if standing is None else CHOICE_STATES.get(standing.choice, AWAITING)


_REVISION_WAITS = "New Design and Build work waits until the owner approves the revised plan."


def _next_step(plan: Plan, state: str) -> str:
    review = review_command(plan.target.repository, plan.target.workstream)
    if isinstance(plan.result, NotReady):
        revising = plan.result.revision is not None and plan.checkpoint.policy == ASK
        return f"{plan.result.next_step} {_REVISION_WAITS}" if revising else plan.result.next_step
    if state == AUTO:
        return f"Build does not wait for the owner. The owner can read this exact plan in a terminal with `{review}`."
    if state == APPROVED:
        return ("The owner approved this exact plan. Continue the session that drives this Workstream; it can request "
                "its Design or a Build now. Every other gate still applies, Design approval included.")
    if plan.checkpoint.period is None:
        return (f"New Design and Build work waits for the owner's approval, but the setting was not turned on by the owner's command. The "
                f"owner runs `{policy_command(plan.target.repository)} --set ask`, then `{review}`.")
    if state == CHANGES_REQUESTED:
        return _delivery_step(plan, f"{review} --choice {REQUEST_CHANGES} --why TEXT")
    waits = "The owner holds this plan, so new Design and Build work waits." if state == HELD else \
        "New Design and Build work waits for the owner's approval."
    return (f"{waits} The owner reads this exact plan in a terminal with `{review}` and decides with "
            f"`{review} --choice approve`, `--choice hold` or `--choice {REQUEST_CHANGES} --why TEXT`.")


def _delivery_step(plan: Plan, command: str) -> str:
    request = requested_changes(plan)
    assert request is not None
    closed = (f"The owner requested changes to this exact plan (decision {request.row_id}), so it cannot be approved and "
              "new Design and Build work waits.")
    if standing_request(plan) is None:
        return (f"{closed} That request no longer applies: the setting was turned on again or another choice followed. "
                f"The owner requests changes again in a terminal with `{command}`.")
    return (f"{closed} No Define Card delivers the request yet. The owner finishes the delivery in a terminal by "
            f"repeating `{command}` with the same feedback, which that decision records in the Decision Trail.")


def plan_status(plan: Plan) -> dict[str, Any]:
    """``{state, version, next_step}``: no document text."""
    state = plan_state(plan)
    return {"state": state, "version": plan.version, "next_step": _next_step(plan, state)}


def review_command(repository: str, workstream: str) -> str:
    return f"hermes factonio plan review {repository} {workstream}"


def policy_command(repository: str) -> str:
    return f"hermes factonio plan policy {repository}"


def build_refusal(plan: Plan) -> Optional[str]:
    """Why no Design or Build of ``plan`` may be created now, or ``None``."""
    state = plan_state(plan)
    return None if state in (AUTO, APPROVED) else _next_step(plan, state)


# --- the plan's Design -------------------------------------------------------------------------------------------------


def plan_line(version: str, decision_id: str) -> str:
    """The header line of a Card admitted under an approved plan."""
    return f"- Approved plan: version `{version}`, owner decision `{decision_id}`\n"


def stamped_version(header: str) -> Optional[str]:
    match = _PLAN_LINE_RE.search(header)
    return match.group(1) if match else None


def design_key(header: str) -> Optional[str]:
    """The key of the one Design Card's directory a Design Card's ``header`` writes to, or a Build Card's links."""
    match = _DESIGN_KEY_RE.search(header)
    return match.group(1) if match else None


def ui_signal(metadata: Mapping[str, Any]) -> Optional[bool]:
    """Define's ``has_ui`` from its completed run's ``metadata``: ``None`` when it reported none; only a literal
    ``false`` reads as no UI."""
    value = metadata.get("has_ui")
    return None if value is None else value is not False


def _decision_wait(card_id: str, choice: Optional[str], approval: str) -> Optional[str]:
    if choice == DESIGN_DECISION_CHOICES["request_design_revision"]:
        return (f"The owner asked for a revision of Design Card {card_id}, so that Design is not used. Start a revised "
                "Design with that feedback.")
    if approval != AUTO and choice != DESIGN_DECISION_CHOICES["approve_design"]:
        return (f"Design Card {card_id} waits for the owner's Design decision. A plan approval does not decide it. The "
                "owner approves that Card or requests a revision of it.")
    return None


def _newest_design(version: Optional[str], designs: Sequence[DesignFacts]) -> DesignFacts:
    """The completed Design of plan ``version``: only the newest Design counts, never an older one behind it."""
    made, unjudged = _results(designs)
    if unjudged:
        raise PlanRefused("A Design Arena has not been judged yet. Wait for its synthesis or start a new Design.")
    if not made:
        raise PlanRefused("This plan needs a Design before Build and has none. Start its Design first.")
    newest = made[-1]
    if newest.version != version:
        raise PlanRefused(f"The newest Design Card {newest.card_id} was not made for this exact approved plan. Start a "
                          "new Design.")
    if not _completed(newest):
        raise PlanRefused(f"The newest Design Card {newest.card_id} has not completed. Finish it or start a new Design.")
    return newest


def due_design(version: Optional[str], designs: Sequence[DesignFacts], choices: Mapping[str, str], *,
               ui: Optional[bool], enabled: bool, approval: str) -> Optional[DesignFacts]:
    """The completed Design a Build of plan ``version`` is bound to, or ``None`` when none is due; `PlanRefused` with
    the reason while a due one is missing, unfinished or undecided.

    It is due when Define signalled UI work (``ui``) and the provider is ``enabled``, or when one was commissioned and
    not withdrawn: for the current Define result, or for any when Define left ``ui`` unknown. With the provider off, only
    a Design of this exact plan counts. ``designs`` are oldest first; ``choices`` maps a Design Card to its effective
    canonical decision."""
    designs = [card for card in designs if enabled or card.version == version]
    commissioned = any(not card.withdrawn and (card.follows_define or ui is None) for card in designs)
    if not commissioned and not (ui and enabled):
        return None
    design = _newest_design(version, designs)
    wait = _decision_wait(design.card_id, choices.get(design.card_id), approval)
    if wait is not None:
        raise PlanRefused(wait)
    return design


def linked_design(key: Optional[str], designs: Sequence[DesignFacts], choices: Mapping[str, str]) -> Optional[DesignFacts]:
    """The completed Design whose directory ``key`` a Build links, ``None`` once the owner asked for its revision."""
    return next((card for card in designs if key is not None and card.key == key and _completed(card)
                 and _decision_wait(card.card_id, choices.get(card.card_id), AUTO) is None), None)


def newest_completed(designs: Sequence[DesignFacts]) -> Optional[DesignFacts]:
    return next((card for card in reversed(designs) if card.kind != CANDIDATE and _completed(card)), None)


def _closed_verdict(plan: Plan, choice: str, why: Optional[str]) -> Verdict:
    """`choice_verdict` of a version the owner requested changes to: only a request that no longer applies can be made
    again."""
    request = standing_request(plan)
    if choice == REQUEST_CHANGES and request is None:
        return ALLOWED
    if choice == REQUEST_CHANGES and request is not None and request.why == why:
        return Verdict(False, "standing", "These changes are already requested; nothing new was recorded.")
    return Verdict(False, "settled", "The owner already requested changes to this exact plan, which settles it; nothing "
                                     f"new was recorded. {_next_step(plan, CHANGES_REQUESTED)}")


def choice_verdict(plan: Plan, choice: str, why: Optional[str] = None) -> Verdict:
    """Whether the owner may record ``choice`` (with feedback ``why``) on ``plan`` now. An approval or a request for
    changes settles its version; a hold does not."""
    state = plan_state(plan)
    if state == NOT_READY:
        return Verdict(False, "not_ready", f"This plan is not ready for review. {_next_step(plan, state)}")
    if state == AUTO:
        return Verdict(False, "auto", "Plan approval is off for this Repository, so there is nothing to decide. The "
                                      f"owner turns it on with `{policy_command(plan.target.repository)} --set ask`.")
    if plan.checkpoint.period is None:
        return Verdict(False, "no_period", _next_step(plan, state))
    if choice not in CHOICE_STATES:
        return Verdict(False, "unknown_choice", "Unknown choice.")
    if state == CHANGES_REQUESTED:
        return _closed_verdict(plan, choice, why)
    if state == CHOICE_STATES[choice]:
        return Verdict(False, "standing", f"This exact plan is already {state}; nothing new was recorded.")
    if state == APPROVED:
        return Verdict(False, "settled", "The owner already approved this exact plan, which settles it. A new Define "
                                         "result needs a fresh choice.")
    return ALLOWED


# Part of the terms a recorded request is matched against until it is delivered (`request_due`): a new REQUEST_CHANGES
# text strands the requests recorded under this one. Explain more in `CHOICE_NOTES`, which binds nothing.
CHOICE_EFFECTS: Mapping[str, str] = {
    APPROVE: ("The Design of this exact plan may start and every eligible Unit of it may be built while plan approval "
              "stays on. This approves no Design, waives no other gate, and starts, publishes and lands nothing."),
    HOLD: "This plan keeps waiting and no new Design or Build of it is created. You can review it and choose again later.",
    REQUEST_CHANGES: ("This exact plan can no longer be approved. The whole plan goes back to Define in this Workstream as "
                      "one new Define Card with this feedback and the original request, and Build waits until you "
                      "approve its replacement. No Build starts, no Retry is spent and no other approval changes."),
}
CHOICE_NOTES: Mapping[str, str] = {REQUEST_CHANGES: " New Design work waits with Build."}


def feedback_failure(why: Any) -> Optional[str]:
    """Why ``why`` cannot be sent to Define exactly as given, or ``None``. The message never repeats it."""
    if isinstance(why, str) and why.strip() and len(why) <= FEEDBACK_MAX_CHARS and is_utf8_text(why) \
            and all(char == "\n" or _inert_char(char) == char for char in why) and barrier_text(why) == why:
        return None
    return (f"--why must be 1 to {FEEDBACK_MAX_CHARS} characters of visible text (line breaks and tabs are fine) "
            "without a secret, a URL, an absolute host path or private verification material.")


def _request_id(target: Target) -> str:
    return f"plan:{target.repository}:{target.workstream}"


def _choice_digest(target: Target, choice: str, version: Any, period: Any, documents: Mapping[str, Any]) -> str:
    return terms_digest({"action": PLAN_DECISION, "effect": CHOICE_EFFECTS[choice], "board": target.board,
                         "repository": target.repository, "workstream": target.workstream, "version": version,
                         "period": period, "documents": dict(documents)})


def choice_terms(plan: Plan, choice: str, why: Optional[str] = None, *, generation: Optional[int] = None,
                 surface: str = CLI) -> Terms:
    """What one owner choice is bound to: the action and its effect, the target, the exact version and documents, the
    enabling period, its feedback, how many choices came before it (``generation``; default: all recorded ones) and the
    ``surface`` it is confirmed on. The terms digest is the same on every surface."""
    checkpoint = plan.checkpoint
    digest = _choice_digest(plan.target, choice, plan.version, checkpoint.period,
                            {d.name: d.sha256 for d in plan.documents})
    return Terms(_request_id(plan.target), len(checkpoint.choices) if generation is None else generation, digest, choice,
                 {} if why is None else {"why": why}, surface)


def decision_evidence(plan: Plan, terms: Terms) -> dict[str, Any]:
    """The ``plan_decision`` evidence of one owner choice: every identity it is pinned to."""
    assert isinstance(plan.result, Producer)
    return {"schema": DECISION_SCHEMA, "choice": terms.choice, "version": plan.version,
            "period": plan.checkpoint.period, "generation": terms.generation, "run_id": plan.result.run_id,
            "documents": {d.name: d.sha256 for d in plan.documents}, "inputs": dict(terms.inputs),
            "terms_digest": terms.terms_digest, "intent": intent_digest(terms), "surface": terms.audience}


def request_due(plan: Plan, decision_id: str) -> Optional[OwnerChoice]:
    """The owner's request ``decision_id`` when it may be delivered now: it stands on this ready plan, and every
    identity its row recorded is still the live one. ``None`` otherwise."""
    request = standing_request(plan)
    if plan_state(plan) != CHANGES_REQUESTED or request is None or request.row_id != decision_id:
        return None
    assert isinstance(plan.result, Producer)
    terms = choice_terms(plan, REQUEST_CHANGES, request.why, generation=len(plan.checkpoint.choices) - 1,
                         surface=str(request.evidence.get("surface")))
    pinned = request.card_id == plan.result.card_id and request.evidence == decision_evidence(plan, terms)
    return request if pinned and feedback_failure(request.why) is None else None


def delivered_request(plan: Plan, why: str) -> Optional[Revision]:
    """The unfinished revision Card of the owner's newest choice, when that is the request with feedback ``why``."""
    revision = plan.result.revision if isinstance(plan.result, NotReady) else None
    checkpoint = plan.checkpoint
    if revision is None or checkpoint.policy != ASK or not checkpoint.choices:
        return None
    newest = checkpoint.choices[-1]
    same = (newest.row_id, newest.period, newest.why) == (revision.decision_id, checkpoint.period, why)
    return revision if same else None


_REVISION_RE = re.compile(r"^- Revises plan version `([0-9a-f]{64})` for owner decision `(d_[0-9a-f]{12})`$", re.MULTILINE)


def revision_stamp(version: str, decision_id: str) -> str:
    """The header line of the one Define Card that delivers the request ``decision_id`` on plan ``version``."""
    return f"- Revises plan version `{version}` for owner decision `{decision_id}`\n"


def revision_decision(header: str) -> Optional[str]:
    """The owner decision a Define Card's trusted ``header`` is stamped with (`revision_stamp`)."""
    match = _REVISION_RE.search(header)
    return match.group(2) if match else None


def revision_section(plan: Plan, request: OwnerChoice) -> str:
    """What a revision Card asks of Define. Each feedback line is quoted, so it can never pass for a Card heading or
    stamp."""
    assert isinstance(plan.result, Producer) and request.why is not None
    quoted = "\n".join(f"> {line}" for line in request.why.split("\n"))
    return (
        "## Owner Revision Request\n"
        f"The owner reviewed the plan Define Card `{plan.result.card_id}` delivered and requested changes (decision "
        f"`{request.row_id}`). Their feedback, quoted:\n\n{quoted}\n\n"
        "The documents at the output paths above are that plan. Return the whole plan with this feedback satisfied: the "
        "Request and every other obligation of this Card still apply, and what the feedback does not affect stays.\n"
        "Write both `spec.md` and `acceptance.md` in this run, even where their text stays the same: the owner can review "
        "only documents the completed run wrote. The replacement goes back to the owner for approval.\n"
    )


POLICY_EFFECTS: Mapping[str, str] = {
    ASK: ("Every new Design and Build waits until the owner approves its exact plan; quick and skip-Define starts are refused. "
          "Approvals given before now do not count. Work already created keeps running."),
    AUTO: "Designs and Builds no longer wait for a plan approval. No plan is approved by this, and no other gate changes.",
}


def policy_terms(repository: str, old: str, period: Optional[str], new: str) -> Terms:
    """What one owner change of the plan approval setting is bound to: the Repository, old and new values."""
    if new not in PLAN_APPROVAL_POLICIES:
        raise ValueError(f"plan_approval must be one of {', '.join(PLAN_APPROVAL_POLICIES)}")
    digest = terms_digest({"action": "plan_policy", "effect": POLICY_EFFECTS[new], "repository": repository,
                           "old": old, "period": period, "new": new})
    return Terms(f"plan_policy:{repository}", 0, digest, new, {"old": old}, "cli")


# --- inert display ---------------------------------------------------------------------------------------------------

_OTHER_HOME_RE = re.compile(r"(?<![\w.])/(?:home|Users)/[^/\s`'\"<>()]+|(?<![\w./])/root(?=/)")
OTHER_HOME = "<home>"


def _inert_char(char: str) -> str:
    hidden = unicodedata.category(char) in ("Cc", "Cf", "Zl", "Zp", "Co", "Cn") or ord(char) in INVISIBLE_CODE_POINTS
    return f"<U+{ord(char):04X}>" if hidden and char != "\t" else char


def inert_lines(text: str, places: Mapping[str, str]) -> tuple[list[str], int]:
    """``(every line of text, how many host locations were shortened)``. Control, format and invisible characters show
    as ``<U+XXXX>``; each host location of ``places`` (absolute directory -> label) and any other home directory shows
    as its label with the rest of the path kept. Nothing else is changed or left out."""
    count = 0
    for root in sorted(places, key=len, reverse=True):
        text, n = re.subn(re.escape(root) + r"(?![\w-])", places[root], text)
        count += n
    text, n = _OTHER_HOME_RE.subn(OTHER_HOME, text)
    lines = [line.removesuffix("\r") for line in text.split("\n")]
    if lines[-1] == "":
        lines.pop()
    return ["".join(map(_inert_char, line)) for line in lines], count + n


_KIND_LABEL = {DEFINE: "Define Card", SYNTHESIS: "Define Arena synthesis Card"}


def render_review(plan: Plan, choice: Optional[str] = None) -> str:
    """The whole review of a ready ``plan`` as inert text: identity first, then every line of every document behind ``| ``, so document
    text can never pass for the review's own lines."""
    target, producer, documents = plan.target, plan.result, plan.documents
    assert isinstance(producer, Producer)
    shown = {d.name: inert_lines(d.text, plan.places) for d in documents if d.text is not None}
    head = [
        "Plan review: preview only. Nothing is recorded, approved or started." if choice is None else
        f"Plan review: read this exact plan before you confirm '{choice}'. Nothing is recorded until you do.",
        f"Repository: {target.repository}",
        f"Workstream: {target.workstream}",
        f"Produced by: {_KIND_LABEL[producer.kind]} {producer.card_id}, run {producer.run_id}",
        f"Version: {plan.version}",
        f"State: {plan_state(plan)}",
    ]
    for d in documents:
        head.append(f"{d.name}: not delivered by this Define result" if d.text is None else
                    f"{d.name}: sha256 {d.sha256}, {len(d.text.encode('utf-8'))} bytes, {len(shown[d.name][0])} lines")
    shortened = sum(count for _, count in shown.values())
    if shortened:
        head.append(f"{shortened} host location(s) are shortened to a <label>; the rest of each path is shown.")
    head.append("Each document line starts with '| '. Control and invisible characters show as <U+XXXX>.")
    for name, (lines, _) in shown.items():
        head += ["", f"===== {name} =====", *(f"| {line}" for line in lines), f"===== end of {name} ====="]
    return "\n".join(head) + "\n"
