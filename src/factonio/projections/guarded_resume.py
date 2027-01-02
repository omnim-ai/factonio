"""Whether one saved answer still addresses the exact worker wait it was given for (pure, zero I/O).

`SavedWait` is the immutable evidence the answer owner saved: the board file, the Card, its ``blocked`` event and run,
the structured request revision with a digest of its terms, and the answer comment. `board_refusal` and
`trail_refusal` prove that wait against facts read now and name what does not match; anything missing, malformed or
unclassified refuses. `landing_allowed` and `released_event` judge the transition Hermes makes and the audit event it
leaves. `orchestrator.guarded_resume` owns every read, the guard and the attempt. Reasons are codes: no path, answer or
request text ever appears in one.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields
from typing import Any, Literal, Optional

from ..foundation.vocabulary import WORKER_PROFILE
from ..ledger.events import recorded
from . import interventions as iv

# Events that may follow the block without touching the wait. Every other kind, known or not, refuses.
_EVIDENCE_KINDS = frozenset({"commented", "attached"})
_BLOCK_PAYLOAD = frozenset({"reason", "kind", "recurrences", "source_status"})
_IDLE_COLUMNS = ("scheduled_until", "claim_lock", "claim_expires", "worker_pid", "current_run_id")

Row = Mapping[str, Any]


def _positive(value: Any) -> bool:
    return type(value) is int and value > 0


@dataclass(frozen=True)
class WorkerWait:
    """The wait a worker question addresses. ``board`` is the real path of its `kanban.db`,
    ``generation`` its `store_kanban.board_mark` and ``device`` its ``st_dev``, all as saved with the answer.
    ``ValueError`` names a malformed field, never its value."""

    board: str
    generation: str
    device: int
    workstream: str
    card_id: str
    block_event_id: int
    run_id: int
    request_id: str
    terms_digest: str
    recurrences: int = field(default=1, kw_only=True)

    def __post_init__(self) -> None:
        for item in fields(self):
            value = getattr(self, item.name)
            text = type(value) is str and bool(value.strip()) and "\0" not in value
            if not (text if item.type == "str" else _positive(value)):
                raise ValueError(f"{item.name}: malformed saved wait evidence")


@dataclass(frozen=True)
class SavedWait(WorkerWait):
    """Only a wait with its answer on the Card can be released."""

    comment_id: int


@dataclass(frozen=True)
class ResumeOutcome:
    """``released``: this attempt released the wait (``landing``: where Hermes put the Card, never that a worker
    started; ``event_id``: its one ``unblocked`` or ``specified`` event). ``refused``: this attempt changed nothing. ``unknown``: it may
    have released the wait, so it must not be retried automatically. The saved answer is untouched in every case."""

    state: Literal["released", "refused", "unknown"]
    reason: str
    landing: Optional[str] = None
    event_id: Optional[int] = None


@dataclass(frozen=True)
class Grant:
    """What the guard allowed inside the board transaction: the Card's new status and the id its event must get."""

    landing: str
    event_id: int
    recovered: bool = False


def terms_digest(request: iv.Request) -> str:
    """The binding of a saved answer to the exact terms of a validated request (`interventions.validate_request`)."""
    return hashlib.sha256(json.dumps(recorded(dict(request)), sort_keys=True).encode("utf-8")).hexdigest()


# --- the board -------------------------------------------------------------------------------------------------------


def _card_refusal(wait: WorkerWait, task: Optional[Row], skills: Sequence[str]) -> Optional[str]:
    if task is None or task["id"] != wait.card_id or task["workstream"] != wait.workstream:
        return "card_mismatch"
    if task["assignee"] != WORKER_PROFILE or not iv.factonio_card(skills):
        return "not_a_worker_card"
    if task["status"] not in ("blocked", "triage") or task["block_kind"] != "needs_input":
        return "not_waiting"
    return "card_active" if any(task[c] is not None for c in _IDLE_COLUMNS) else None


def _run_refusal(wait: WorkerWait, runs: Sequence[Row]) -> Optional[str]:
    """The wait's run is the Card's newest and ended blocked, and no run of the Card is open."""
    if not runs or runs[-1]["id"] != wait.run_id or any(not _positive(r["ended_at"]) for r in runs):
        return "run_mismatch"
    ended = (runs[-1]["status"], runs[-1]["outcome"], runs[-1]["profile"])
    return None if ended == ("blocked", "blocked", WORKER_PROFILE) else "run_mismatch"


def _one(events: Sequence[Row], kind: str, run_id: int) -> Optional[Row]:
    found = [e for e in events if e["kind"] == kind and e["run_id"] == run_id]
    return found[0] if len(found) == 1 and isinstance(found[0]["payload"], Mapping) else None


def _block(wait: WorkerWait, events: Sequence[Row]) -> Optional[Row]:
    """One direct needs-input stop after the run's only claim. All qualified hosts route at two."""
    blocks = [e for e in events if e["kind"] in iv.BLOCK_KINDS and e["run_id"] == wait.run_id]
    claim = _one(events, "claimed", wait.run_id)
    if len(blocks) != 1 or claim is None or not claim["id"] < blocks[0]["id"] == wait.block_event_id:
        return None
    payload = blocks[0]["payload"]
    if not isinstance(payload, Mapping) or type(payload.get("recurrences")) is not int or payload["recurrences"] != wait.recurrences:
        return None
    if blocks[0]["kind"] == "block_loop_detected":
        if (set(payload) != _BLOCK_PAYLOAD | {"limit"} or type(payload["limit"]) is not int
                or payload["limit"] != 2 or payload["recurrences"] < payload["limit"]):
            return None
    elif set(payload) != _BLOCK_PAYLOAD or payload["recurrences"] != 1:
        return None
    source = claim["payload"].get("source_status", "ready")
    exact = (payload["kind"] == "needs_input" and source in ("ready", "review") and payload["source_status"] == source
             and type(claim["payload"].get("run_id")) is int and claim["payload"]["run_id"] == wait.run_id)
    return payload if exact else None


def _holder(event: Row) -> Optional[tuple[int, str]]:
    """The interpreter and claim a worker event names."""
    payload = event["payload"]
    if not isinstance(payload, Mapping) or not _positive(payload.get("pid")) or type(payload.get("claim_lock")) is not str:
        return None
    return payload["pid"], payload["claim_lock"]


def _ended_turn(wait: WorkerWait, events: Sequence[Row]) -> Optional[Row]:
    """The one ``worker_result`` Hermes appends when the worker that asked ends its turn: after the block, from the
    interpreter last bound to the wait's run under that run's claim. Hermes changes no Card or run with it."""
    claim = _one(events, "claimed", wait.run_id)
    bound = [e for e in events if (e["kind"], e["run_id"]) == ("worker_bound", wait.run_id)]
    ended = [e for e in events if (e["kind"], e["run_id"]) == ("worker_result", wait.run_id)
             and e["id"] > wait.block_event_id]
    if claim is None or not bound or len(ended) != 1:
        return None
    holder = _holder(ended[0])
    own = holder is not None and holder == _holder(bound[-1]) and holder[1] == claim["payload"].get("lock")
    return ended[0] if own else None


def _moves_wait(wait: WorkerWait, event: Row, ended: Optional[Row]) -> bool:
    if event["kind"] == "worker_result":
        return event is not ended
    if event["kind"] == "terminal_worker_reaped":
        return bool(event["run_id"] != wait.run_id)
    if event["kind"] != "linked":
        return event["kind"] not in _EVIDENCE_KINDS
    payload = event["payload"]
    return not (isinstance(payload, Mapping) and set(payload) == {"parent", "child"}
                and payload["child"] == wait.card_id)


def _moves(wait: WorkerWait, events: Sequence[Row]) -> list[Row]:
    """Every event after the block that is not plain evidence, in durable event order."""
    ended = _ended_turn(wait, events)
    return [e for e in events if e["id"] > wait.block_event_id and _moves_wait(wait, e, ended)]


def board_refusal(wait: WorkerWait, board: Row) -> Optional[str]:
    """Why ``board`` (``task``, ``skills``, the Card's whole ``events`` and ``runs`` by id, ``comment``) does not hold
    exactly ``wait``, or ``None``."""
    task, events, comment = board["task"], board["events"], board["comment"]
    refusal = _card_refusal(wait, task, board["skills"]) or _run_refusal(wait, board["runs"])
    if refusal is not None:
        return refusal
    block = _block(wait, events)
    if (block is None or block["recurrences"] != task["block_recurrences"]
            or ("limit" in block) != (task["status"] == "triage")):
        return "block_mismatch"
    if _moves(wait, events):
        return "wait_changed"
    if isinstance(wait, SavedWait) and (comment is None or (comment["id"], comment["task_id"]) != (wait.comment_id, wait.card_id)):
        return "answer_missing"
    return None


def landing_allowed(wait: WorkerWait, board: Row, landing: Any) -> bool:
    """A repeated stop always goes through the parent-gated queue first."""
    block = _block(wait, board["events"])
    return block is not None and (landing == "todo" or "limit" not in block and landing == block["source_status"])


def first_release(wait: WorkerWait, board: Row) -> Grant | None:
    """Only the first move of this stop can confirm a release, even after an interrupted receipt."""
    block, moves = _block(wait, board["events"]), _moves(wait, board["events"])
    if block is None or not moves or moves[0]["run_id"] is not None:
        return None
    source, first = block["source_status"], moves[0]
    if "limit" in block:
        recovered = first["kind"] == "triage_escalation_recovered"
        if recovered:
            if first["payload"] is not None or len(moves) < 2 or moves[1]["id"] != first["id"] + 1:
                return None
            first = moves[1]
        if first["kind"] == "specified" and first["payload"] is None and first["run_id"] is None:
            return Grant("todo", first["id"], recovered)
    elif first["kind"] == "unblocked":
        for landing in (source, "todo"):
            payload = None if landing == source == "ready" else {"status": landing, "resume_status": source}
            if first["payload"] == payload:
                return Grant(landing, first["id"])
    return None


def released_event(wait: WorkerWait, board: Row, grant: Grant) -> bool:
    return first_release(wait, board) == grant


def promotion_allowed(wait: SavedWait, board: Row, grant: Grant, landing: Any) -> bool:
    """Hermes checks readiness in a second transaction. Only our own just-specified Card may move."""
    block, task = _block(wait, board["events"]), board["task"]
    if (block is None or "limit" not in block or landing != block["source_status"]
            or task["status"] != "todo" or not released_event(wait, board, grant)):
        return False
    # Recheck the whole wait except for the one transition we just proved.
    before = dict(task, status="triage")
    release_ids = {grant.event_id}
    if grant.recovered:
        if (task["block_kind"], task["block_recurrences"]) != (None, 0):
            return False
        before.update(block_kind="needs_input", block_recurrences=wait.recurrences)
        release_ids.add(grant.event_id - 1)
    prior = dict(board, task=before, events=[e for e in board["events"] if e["id"] not in release_ids])
    return board_refusal(wait, prior) is None


# --- the Decision Trail ----------------------------------------------------------------------------------------------


def _earlier_run(wait: WorkerWait, row: Row) -> bool:
    """A row of an earlier run of the Card. An unreadable or later run id is never one, so it must match and cannot."""
    run_id = row["evidence"].get("run_id")
    return _positive(run_id) and run_id < wait.run_id


def _is_revision(wait: WorkerWait, row: Row, previous: Optional[Row], following: Optional[Row]) -> bool:
    """``row`` is a worker request of the wait's run at its place in one unforked supersession chain."""
    request, _ = iv.validate_request(row["evidence"])
    return (request is not None and request["run_id"] == wait.run_id and row["decision"] == iv.REQUEST_DECISION
            and (row["workstream"], row["actor"], row["result"]) == (wait.workstream, "worker", "recorded")
            and row["supersedes_id"] == (None if previous is None else previous["id"])
            and row["superseded_by"] == ([] if following is None else [following["id"]]))


def trail_refusal(wait: WorkerWait, trail: Row) -> Optional[str]:
    """Why ``trail`` (``boards``: every origin, pause and resume row of the Workstream; ``requests``: every request
    and role-drift row of the Card with its supersession; both in append order) does not prove ``wait``'s board and
    current request revision, or ``None``. A row that names no board never means this one."""
    boards, rows = trail["boards"], [r for r in trail["requests"] if not _earlier_run(wait, r)]
    if not any(r["decision"] == "request.accepted" for r in boards) \
            or any(r["evidence"].get("board") != wait.board for r in boards):
        return "board_unproven"
    chain = zip(rows, [None, *rows], [*rows[1:], None], strict=False)
    if not rows or not all(_is_revision(wait, *links) for links in chain):
        return "request_unproven"
    request, _ = iv.validate_request(rows[-1]["evidence"])
    if rows[-1]["id"] != wait.request_id or request is None or terms_digest(request) != wait.terms_digest:
        return "request_changed"
    return None
