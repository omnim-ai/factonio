"""The owner's one-click answer to a worker's structured question, and the resume it owes (pure, zero I/O).

`question` is what may be answered now: the validated ``decision`` bound to a Card's current ``needs_input`` block, named
by `interventions.block_key`. `served` turns it into the inbox item's actions: one ``answer_worker`` per option, or, once
an answer is saved, only ``resume_worker``. Every action pins the question and an `intent`: a digest of its terms, the
operation and the choice. A saved answer is one ``worker_answer`` Trail row naming the one comment it added
(`Answer`). The row counts only while that exact comment is on the Card (`saved_answer`): both are written under one
board transaction and the Trail commits first, so a row without its comment is an attempt that never took effect. The
row itself therefore claims no result: `taxonomy.answer_outcome` words it for every reader that shows Trail rows.
`orchestrator.worker_answer` owns every read and write; which Card a wait releases is `guarded_resume`'s decision.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, NamedTuple, Optional

from . import interventions as iv
from .actions import action
from .guarded_resume import SavedWait, terms_digest

ANSWER_DECISION = iv.ANSWER_DECISION
ANSWER_SCHEMA = 1
ANSWER_KIND, RESUME_KIND = "answer_worker", "resume_worker"
KINDS: frozenset[str] = frozenset({ANSWER_KIND, RESUME_KIND})
ANSWER_OP, RESUME_OP = "answer", "resume"
COMMENT_AUTHOR = "owner"
ANSWER_EFFECT = "Click Send to post that answer as a comment and resume only this Card."
RESUME_EFFECT = "Retries only this Card. No new answer or comment."
OWNER_ONLY = "Only the Repository owner can answer. This Factonio runs for a worker, so it cannot send."
HOST_UNSUPPORTED = "This Hermes version is not verified for answering here. Draft in chat instead."
PAUSED = "This Workstream is paused. Resume the Workstream first."
PAUSE_UNKNOWN = "Factonio cannot confirm whether this Workstream is paused, so it cannot resume this Card."
REPLACED = "The worker replaced this question. Nothing was sent. Review the current question."
CLOSED = "This question is closed. Nothing was sent."
UNPROVEN = ("Factonio could not prove this Card still waits on this exact question, so nothing was sent. Refresh, or "
            "draft in chat instead.")
NOT_SAVED = "Your answer was not saved and nothing was sent: a store is unavailable. Try again."
SAVE_UNCONFIRMED = "Factonio cannot confirm whether your answer was saved. Refresh before you do anything else."
UNREADABLE = "Factonio cannot read the saved answer, so it changed nothing. Refresh and try again."
RESUME_UNAVAILABLE = "Your answer is saved, but this Card was not resumed: a store is unavailable. Try again."
NOT_RESUMED = "Your answer is saved, but this attempt did not resume the Card."
SAVED_ENDED = "Your answer is saved. This Card no longer waits on that question, so this attempt did not resume it."
SAVED_REPLACED = ("Your answer is saved for the earlier question. The worker has since asked something new, which was not "
                  "touched.")
RESUME_UNCONFIRMED = ("Your answer is saved, but Factonio cannot confirm whether the Card resumed. Refresh before you do "
                      "anything else.")
_KEY_RE = re.compile(rf"k[0-9a-f]{{{iv.REQUEST_KEY_HEX}}}")
_INTENT_RE = re.compile(r"[0-9a-f]{64}")
_ROW_KEYS = frozenset({"schema", "request_key", "option_id", "option_label", "comment_sha256", "wait"})

Row = Mapping[str, Any]


class Question(NamedTuple):
    """One answerable question: its key, the block event and run that wait on it and the bound request revision."""

    key: str
    event_id: int
    run_id: int
    request_id: str
    request: iv.Request

    def label(self, option_id: Any) -> Optional[str]:
        return next((o["label"] for o in self.request["options"] if o["id"] == option_id), None)


@dataclass(frozen=True)
class Answer:
    """One saved answer: its Trail row, the question and option it names and the exact wait it addressed."""

    id: str
    request_key: str
    option_id: str
    option_label: str
    comment_sha256: str
    wait: SavedWait


def question(card_id: Any, status: Any, block: Optional[Row]) -> Optional[Question]:
    """The question a ``blocked`` Card waits on, from its `intervention_reads.load_blocks` fact; ``None`` for anything
    but a valid ``decision`` bound to its own ``needs_input`` block (a parked, guard-stopped or legacy one included)."""
    event = (block or {}).get("event")
    row = iv.bind(event, (block or {}).get("rows") or ())
    key = iv.block_key(card_id, event, row)
    if event is None or row is None or key is None or row["decision"] != iv.REQUEST_DECISION:
        return None
    request, _ = iv.validate_request(row["evidence"])
    waits = (status, event["kind"], event["payload"].get("kind")) == ("blocked", "blocked", "needs_input")
    if request is None or request["kind"] != "decision" or not waits:
        return None
    return Question(key, event["id"], event["run_id"], str(row["id"]), request)


def intent(asked: Question, op: str, choice: str) -> str:
    """The binding of one click to ``asked``'s current terms, the operation and its choice (the option id of an
    ``answer``; the saved answer's row id of a ``resume``)."""
    parts = [asked.key, asked.request_id, terms_digest(asked.request), op, choice]
    return hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()


def wait_of(asked: Question, board: tuple[str, str, int], workstream: str, card_id: str, comment_id: int) -> SavedWait:
    """The exact wait of ``asked`` on ``board`` (path, generation, device) with the comment that answers it."""
    return SavedWait(*board, workstream=workstream, card_id=card_id, block_event_id=asked.event_id, run_id=asked.run_id,
                     request_id=asked.request_id, terms_digest=terms_digest(asked.request), comment_id=comment_id)


# --- the saved answer ------------------------------------------------------------------------------------------------


def comment_body(asked: Question, label: str, decision_id: str) -> str:
    """The one comment of an answer. It names its Trail row, so no other comment has the same text."""
    return f"Owner's answer: {label}\n\nQuestion: {asked.request['headline']}\nRecorded as decision {decision_id}."


def comment_digest(author: Any, body: Any) -> str:
    return hashlib.sha256(json.dumps([author, body]).encode("utf-8")).hexdigest()


def answer_evidence(asked: Question, option_id: str, comment_sha256: str, wait: SavedWait) -> dict[str, Any]:
    return {"schema": ANSWER_SCHEMA, "request_key": asked.key, "option_id": option_id,
            "option_label": asked.label(option_id), "comment_sha256": comment_sha256, "wait": asdict(wait)}


def answer_of(row: Row) -> Optional[Answer]:
    """The `Answer` of a well-formed ``worker_answer`` row, else ``None`` (nothing is coerced)."""
    evidence = row.get("evidence")
    if row.get("decision") != ANSWER_DECISION or not isinstance(evidence, Mapping) or set(evidence) != _ROW_KEYS \
            or type(evidence["schema"]) is not int or evidence["schema"] != ANSWER_SCHEMA:
        return None
    key, option, label, digest = (evidence[k] for k in ("request_key", "option_id", "option_label", "comment_sha256"))
    try:
        wait = SavedWait(**evidence["wait"])
    except (TypeError, ValueError):
        return None
    whole = all(isinstance(t, str) and t for t in (key, option, label, digest))
    return Answer(str(row["id"]), key, option, label, digest, wait) if whole else None


def saved_answer(rows: Sequence[Row], comments: Mapping[int, str], request_key: Any) -> Optional[Answer]:
    """The answer saved for ``request_key`` among one Card's ``rows``: its comment (``comments``: id ->
    `comment_digest` of the comments on that Card) must be the very one it added."""
    found = [a for r in rows if (a := answer_of(r)) is not None and a.request_key == request_key and is_saved(a, comments)]
    return found[-1] if found else None


def is_saved(answer: Answer, comments: Mapping[int, str]) -> bool:
    """Whether ``comments`` (of the answer's own Card) hold the very comment it added."""
    return comments.get(answer.wait.comment_id) == answer.comment_sha256


# --- the inbox item --------------------------------------------------------------------------------------------------


def _action(item_id: str, kind: str, label: str, effect: str, **pins: str) -> dict[str, Any]:
    return action(kind, label, effect, f"/v2/inbox/{item_id}/answer", pins=pins, confirmation="none")


def served(item_id: str, status: Any, card_id: Any, block: Optional[Row], brief: Row
           ) -> tuple[Optional[dict[str, str]], list[dict[str, Any]]]:
    """``(saved answer {option_id, label}, actions)`` of one ``reply_blocked`` item. Only a brief served whole is
    answerable: a withheld one has no option to choose from."""
    asked = question(card_id, status, block)
    if asked is None or (brief["type"], brief["provenance"]) != ("decision", "structured"):
        return None, []
    held = saved_answer((block or {}).get("rows") or (), (block or {}).get("comments") or {}, asked.key)
    if held is None:
        return None, [_action(item_id, ANSWER_KIND, "Send", ANSWER_EFFECT, request_key=asked.key, op=ANSWER_OP,
                              option_id=o["id"], intent=intent(asked, ANSWER_OP, o["id"])) for o in brief["options"]]
    label = next((o["label"] for o in brief["options"] if o["id"] == held.option_id), held.option_label)
    return {"option_id": held.option_id, "label": label}, [
        _action(item_id, RESUME_KIND, "Retry resume", RESUME_EFFECT, request_key=asked.key, op=RESUME_OP,
                intent=intent(asked, RESUME_OP, held.id))]


def is_answerable(item: Row) -> bool:
    return any(a["kind"] in KINDS for a in item["actions"])


def unavailable_reason(*, worker: bool, host: bool, paused: Optional[bool]) -> Optional[str]:
    """Why no answer or resume can be sent now, or ``None``: a worker origin, a Hermes the guarded resume does not
    support, then a paused Workstream or one whose pause state is unknown."""
    if worker:
        return OWNER_ONLY
    if not host:
        return HOST_UNSUPPORTED
    return None if paused is False else PAUSED if paused else PAUSE_UNKNOWN


def withheld(item: Row, reason: str) -> dict[str, Any]:
    """``item`` with its answer and resume actions disabled for ``reason``."""
    return {**item, "actions": [{**a, "enabled": False, "disabled_reason": reason} if a["kind"] in KINDS else a
                                for a in item["actions"]]}


def pins_of(body: Any) -> Optional[dict[str, str]]:
    """The pins of a `POST /v2/inbox/{item_id}/answer` body, exactly as an action serves them, else ``None``."""
    if not isinstance(body, Mapping) or body.get("confirmed") is not True:
        return None
    pins = {k: v for k, v in body.items() if k != "confirmed"}
    names = {"request_key", "op", "intent"} | ({"option_id"} if pins.get("op") == ANSWER_OP else set())
    if set(pins) != names or not all(isinstance(v, str) for v in pins.values()) or pins["op"] not in (ANSWER_OP, RESUME_OP):
        return None
    shaped = _KEY_RE.fullmatch(pins["request_key"]) and _INTENT_RE.fullmatch(pins["intent"]) \
        and iv.OPTION_ID_RE.fullmatch(pins.get("option_id", "none"))
    return pins if shaped else None


def matches(item: Row, pins: Mapping[str, str]) -> bool:
    """Whether ``item`` serves exactly the action ``pins`` came from."""
    return any(a["kind"] in KINDS and a["pins"] == pins for a in item["actions"])


# --- refusals --------------------------------------------------------------------------------------------------------


class AnswerRefused(Exception):
    """A submission that did not end in a resumed Card: a `/v2` error ``code`` and what the owner reads."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def replaced() -> AnswerRefused:
    return AnswerRefused("stale_snapshot", REPLACED)


def unproven() -> AnswerRefused:
    return AnswerRefused("stale_snapshot", UNPROVEN)


def unconfirmed(message: str) -> AnswerRefused:
    return AnswerRefused("store_unavailable", message)


def not_saved(reason: str) -> AnswerRefused:
    """Nothing was written: an unsupported Hermes or board (`guarded_resume.Refused` codes), else a store failure."""
    if reason in ("host_unsupported", "storage_unsupported", "board_replaced"):
        return AnswerRefused("conflict", HOST_UNSUPPORTED)
    return AnswerRefused("store_unavailable", NOT_SAVED)


def not_started(op: str, reason: str) -> AnswerRefused:
    """A submission refused before it wrote anything. A ``resume`` is served only for a saved answer, which stays."""
    return unconfirmed(RESUME_UNAVAILABLE) if op == RESUME_OP else not_saved(reason)


def _already_answered(current_key: Optional[str], held: Answer) -> AnswerRefused:
    newer = "" if current_key is None else " The worker has since asked something new, which was not touched."
    return AnswerRefused("conflict", f"Already answered: {held.option_label}.{newer}")


def unreleased(op: str, current_key: Optional[str], held: Answer) -> AnswerRefused:
    """What a refused release of ``held`` leaves: its Card not resumed only while its question is still the open one
    (``current_key``, read after the refusal). An ``answer`` gets here only once it saved ``held`` itself, so it is never
    told what a click that saved nothing is."""
    if current_key == held.request_key:
        return AnswerRefused("resume_pending", NOT_RESUMED)
    if op == ANSWER_OP:
        return AnswerRefused("answer_saved", SAVED_ENDED if current_key is None else SAVED_REPLACED)
    return _already_answered(current_key, held)


def refusal(current_key: Optional[str], held: Optional[Answer], pins: Mapping[str, str]) -> Optional[AnswerRefused]:
    """Why ``pins`` no longer name the open question (``current_key``) or its unanswered state; ``held`` is the answer
    saved for the question they name."""
    waiting = current_key == pins["request_key"]
    if held is not None:
        if waiting:
            return None if pins["op"] == RESUME_OP else AnswerRefused(
                "resume_pending", f"Already answered: {held.option_label}. The Card is not resumed yet. Your choice was not sent.")
        return _already_answered(current_key, held)
    if waiting:
        return None
    return AnswerRefused("not_found", CLOSED) if current_key is None else replaced()


def current_key(item: Optional[Row]) -> Optional[str]:
    """The question ``item`` serves actions for."""
    return next((a["pins"]["request_key"] for a in (item or {}).get("actions", ()) if a["kind"] in KINDS), None)
