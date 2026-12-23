"""Plan review (Pure Core): which Define result of a Workstream is current, the identity of the exact public documents
it delivered, and their inert display.

Only the newest canonical Define producer counts: an ordinary Define Card, a Define amendment or a Define Arena's
judge. Arena candidates and investigations never do. An unfinished, unproven or ambiguous newest producer makes the plan
``not_ready``; an older result never stands in for it. ``plan_version`` binds the board, Repository, Workstream, producing
Card and run and the SHA-256 (or explicit absence) of each document, so any other bytes or run is another version.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional, Sequence, Union

from ..foundation.vocabulary import INVISIBLE_CODE_POINTS
from .panel_parts.stamps import ARENA_TAG_RE

NOT_READY, READY = "not_ready", "ready"
SPEC_NAME, ACCEPTANCE_NAME = "spec.md", "acceptance.md"
DEFINE, SYNTHESIS, CANDIDATE, INVESTIGATION = "define", "synthesis", "candidate", "investigation"
# Trail rows that name the Card they spawned as a canonical Define producer, by producer kind.
ORIGIN_KINDS: Mapping[str, str] = {"start_workstream": DEFINE, "spawn_amendment": DEFINE, "spawn_arena": SYNTHESIS,
                                   "spawn_arena_judge": SYNTHESIS}
_SETTLED = ("done", "archived")


class PlanRefused(Exception):
    """The plan cannot be inspected; the message is a fixed public sentence, safe to show anywhere."""


@dataclass(frozen=True)
class DefineFacts:
    """One Define-phase Card of the Workstream."""

    card_id: str
    status: str
    kind: str
    arena_id: Optional[str]
    runs: tuple[tuple[int, Optional[str]], ...]  # ``(run id, outcome)``

    @property
    def last_run(self) -> tuple[int, Optional[str]]:
        return max(self.runs, key=lambda run: run[0], default=(0, None))


@dataclass(frozen=True)
class Producer:
    card_id: str
    run_id: int
    kind: str  # `DEFINE` or `SYNTHESIS`


@dataclass(frozen=True)
class NotReady:
    """Why no version can be reviewed, and what to do: a fixed public sentence, never document or Card text."""

    next_step: str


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
class Plan:
    """One Workstream's current plan: ``result`` is its producer, or why none can be reviewed. ``places`` maps the host
    directories a display shortens to their labels."""

    target: Target
    result: Union[Producer, NotReady]
    documents: tuple[Document, ...] = ()
    places: Mapping[str, str] = field(default_factory=dict)


def define_kind(header: str, mode: str) -> tuple[str, Optional[str]]:
    """``(kind, arena id)`` of a Define Card from its trusted ``header`` and Workstream mode. An Arena Card that is no
    candidate reads as a synthesis, which must then prove its origin."""
    arena = ARENA_TAG_RE.search(header)
    if arena is not None:
        return CANDIDATE if arena.group(2) == "candidate" else SYNTHESIS, arena.group(1)
    return INVESTIGATION if mode == "investigate" else DEFINE, None


def proven_producers(rows: Iterable[Mapping[str, Any]], repo_slug: str) -> frozenset[tuple[str, str]]:
    """``(card id, kind)`` of every Card a system Trail row records as spawned for ``repo_slug`` (`ORIGIN_KINDS`)."""
    found = set()
    for row in rows:
        kind = ORIGIN_KINDS.get(str(row.get("decision")))
        if kind is None or row.get("result") != "spawned" or row.get("repo_slug") != repo_slug:
            continue
        evidence = row.get("evidence")
        card = evidence.get("judge_task_id") if row["decision"] == "spawn_arena" and isinstance(evidence, Mapping) \
            else row.get("card_id")
        if isinstance(card, str) and card:
            found.add((card, kind))
    return frozenset(found)


def _unjudged_arena(newer: Sequence[DefineFacts]) -> bool:
    """Whether a live Define Arena among the Cards ``newer`` than every producer still waits for its judge Card: its
    synthesis will replace the canonical Specification."""
    return any(card.kind == CANDIDATE and card.status != "archived" for card in newer)


_REDEFINE = "Finish it, or ask the Workstream's driving session for a new Define result, then check the status again."
_NO_PRODUCER = "No Define result exists for this Workstream; only a completed Define can be reviewed."
_REPORT_ONLY = "This Workstream is a report-only investigation; it has no Specification to review."
_ARENA_OPEN = "A Define Arena has not been judged yet; wait for its synthesis, then check the status again."


def current_producer(cards: Sequence[DefineFacts], proven: frozenset[tuple[str, str]]) -> Union[Producer, NotReady]:
    """The one Card and run whose documents are the Workstream's current plan, from its Define ``cards`` (oldest
    first)."""
    producers = [i for i, card in enumerate(cards) if card.kind in (DEFINE, SYNTHESIS)]
    if _unjudged_arena(cards[producers[-1] + 1:] if producers else cards):
        return NotReady(_ARENA_OPEN)
    if not producers:
        return NotReady(_REPORT_ONLY if cards and cards[-1].kind == INVESTIGATION else _NO_PRODUCER)
    newest = cards[producers[-1]]
    run_id, outcome = newest.last_run
    if newest.status not in _SETTLED or outcome != "completed":
        return NotReady(f"The newest Define Card {newest.card_id} has not completed. {_REDEFINE}")
    for older in (cards[i] for i in producers[:-1]):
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


def plan_status(plan: Plan, review_command: str) -> dict[str, Any]:
    """``{state, version, next_step}``: no document text."""
    if isinstance(plan.result, NotReady):
        return {"state": NOT_READY, "version": None, "next_step": plan.result.next_step}
    return {"state": READY, "version": plan_version(plan.target, plan.result, plan.documents),
            "next_step": f"The owner can read this exact plan in a terminal with `{review_command}`."}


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


def render_review(plan: Plan) -> str:
    """The whole review of a ready ``plan`` as inert text: identity first, then every line of every document behind ``| ``, so document
    text can never pass for the review's own lines."""
    target, producer, documents = plan.target, plan.result, plan.documents
    assert isinstance(producer, Producer)
    shown = {d.name: inert_lines(d.text, plan.places) for d in documents if d.text is not None}
    head = [
        "Plan review: preview only. Nothing is recorded, approved or started.",
        f"Repository: {target.repository}",
        f"Workstream: {target.workstream}",
        f"Produced by: {_KIND_LABEL[producer.kind]} {producer.card_id}, run {producer.run_id}",
        f"Version: {plan_version(target, producer, documents)}",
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
