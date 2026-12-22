"""Decision Requests (Domain Operations): reconcile asks with the current records, record owner choices once, run each
authorized effect step at most once, and read coherent snapshots and details.

`reconcile` is the only producer: from one complete read of the governing records it retires, durably, every request
those records no longer carry and opens each proven obligation once. Reads never write. Every write runs its check
inside the Trail's ``BEGIN IMMEDIATE`` transaction. A choice re-reads the governing records there and once more right
before its row is appended, so it commits only on facts that held while it owned the write lock: a later writer of
Kanban, policy or a Harness is ordered after it, and the next reconciliation retires what that writer changed. A
refused, stale or unavailable submission consumes neither its key nor the host's confirmation.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Optional

from ..foundation.vocabulary import barrier_text
from ..trail import decision_requests as store
from ..verification import decision_requests as core
from ..verification.decision_host import Caller, caller_verdict
from ..verification.decision_proof import Interaction, Principal, fingerprint, interaction_verdict

logger = logging.getLogger("factonio.decision_requests")

_STATUS = {"forbidden": 403, "invalid_request": 422, "not_found": 404, "stale_snapshot": 409, "conflict": 409,
           "store_unavailable": 503}
UNAVAILABLE = "Decision requests are unavailable because their store could not be read; nothing was recorded."
_UNCHECKED = ("The decision store is unavailable, so this choice could not be checked or recorded now; an earlier "
              "submission of it may already be recorded. Read the request again before choosing.")
_NOT_FOUND = "No such decision request."
Live = Mapping[str, core.Governing]
_STORE_ERRORS = (sqlite3.Error, OSError, core.Corrupt)


class RequestRefused(Exception):
    """A refused decision-request operation: nothing was written. ``status`` follows the public error contract."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = _STATUS[code], code, message


@contextlib.contextmanager
def _refusals(unavailable: str = UNAVAILABLE) -> Iterator[None]:
    try:
        yield
    except core.Invalid as exc:
        raise RequestRefused(exc.code, exc.message) from None
    except store.IdempotencyConflictError:
        raise RequestRefused("conflict", "This idempotency key was already used for a different choice.") from None
    except _STORE_ERRORS:
        raise RequestRefused("store_unavailable", unavailable) from None


@dataclass(frozen=True)
class Snapshot:
    """One coherent read: the ledger's ``version`` and folded ``states`` with the records governing them."""

    version: str
    states: list[core.RequestState]
    live: Live
    mark: Any = None  # the governing records' own watermark, compared by whoever assembles a larger read


def ledger() -> tuple[str, list[core.RequestState]]:
    """``(watermark, states)`` from one read of the whole ledger (never a window). Read-only; an unreadable store or
    contradictory history is ``store_unavailable``, never an empty or earlier ledger."""
    with _refusals():
        rows = store.read_rows()
        return core.snapshot_version(rows), core.states_of(rows)


def _ruled(states: list[core.RequestState], request_id: str, live: Live) -> core.RequestState:
    """The request as the current records and the ledger's other questions govern it."""
    state = next((s for s in states if s.id == request_id), None)
    if state is None:
        raise core.Invalid("not_found", _NOT_FOUND)
    return core.govern(state, live, states)


def read_request(request_id: str, snapshot: Snapshot, unready: Optional[str]) -> dict[str, Any]:
    """The full safe detail of one request in ``snapshot``, a closed or retired one with its explanation and receipts.
    ``unready``: why the requesting surface cannot record a choice (``None``: it can). Read-only."""
    with _refusals():
        return core.public_detail(_ruled(snapshot.states, request_id, snapshot.live), unready, _running())


# --- reconciliation (the only producer) ---------------------------------------------------------------------------


def propose(slot: Any, facts: Any, proposal: Any, *, current: Callable[[], None] = lambda: None
            ) -> tuple[dict[str, Any], bool]:
    """Reconcile one ask from its trusted ``slot`` and ``facts`` and a proposal (data only): ``(summary, created)``.
    An identical proposal (same generation and terms) is the existing ask unless that one was retired; changed
    evidence, policy, scope, revision, round or consequences append a new revision that ends the old controls
    everywhere. ``current`` raises, inside the write, when the facts were read before a newer change."""
    with _refusals():
        canonical = core.validate_slot(slot)
        kind = core.KINDS[canonical["kind"]]
        trusted, data = core.validate_facts(kind, facts), core.validate_proposal(kind, proposal)
        rid, digest = core.request_id(canonical), core.proposal_terms_digest(canonical, trusted, data)
        seen: list[dict[str, Any]] = []

        def existing(conn: sqlite3.Connection) -> Optional[str]:
            current()
            seen[:] = store.rows_in(conn)
            states = core.states_of(seen)
            if core.occupied(states, rid, (trusted["item_id"], trusted["generation"])):
                raise core.Invalid("conflict", core.TAKEN)  # one served item generation, one open question
            state = next((s for s in states if s.id == rid), None)
            return str(state.proposal["id"]) if state is not None and core.same_terms(
                state, trusted["generation"], digest) else None

        evidence = {"request_id": rid, "slot": canonical, "generation": trusted["generation"], "terms_digest": digest,
                    "facts": core.redacted(trusted), "proposal": core.redacted(data)}
        row, status = store.append(core.PROPOSAL_DECISION, evidence, existing=existing, actor=core.SYSTEM_ACTOR,
                                   phase=core.PHASE, why="Decision request proposed.")
        state = core.fold(seen if status == "existing" else [*seen, row], rid)
        assert state is not None
        return core.public_summary(state), status == "written"


def retire(request_id: str, reason: str, *, current: Callable[[], None] = lambda: None) -> bool:
    """End the current revision for good (``resolved`` or ``stale``): an open one leaves every count and action with
    a safe explanation, a closed one keeps its outcome, and neither can act again whatever its facts return to.
    ``False`` when it was already retired. ``current``: `propose`."""
    target: dict[str, Any] = {}

    def existing(conn: sqlite3.Connection) -> Optional[str]:
        current()
        state = core.fold(store.rows_in(conn), request_id)
        if state is None or state.retired is not None:
            raise core.Invalid("not_found", "No current revision to retire.")
        target.update(request_id=request_id, reason=reason, proposal_id=str(state.proposal["id"]))
        return None

    with _refusals():
        try:
            store.append(core.RETIRED_DECISION, {"request_id": request_id, "reason": reason}, existing=existing,
                         actor=core.SYSTEM_ACTOR, phase=core.PHASE, why=core.RETIREMENTS[reason],
                         late=lambda: {"evidence": target})
        except core.Invalid:
            return False
    return True


def reconcile(live: Live, *, board: str, current: Callable[[], None],
              unknown: frozenset[tuple[str, str]] = frozenset()) -> int:
    """Bring the ledger to one complete read of the governing records of ``board``: retire what they no longer carry,
    then open every obligation that asks. Returns how many rows it wrote; repeating it, or running it concurrently
    or after a crash, writes none and resets no disposition. ``current`` raises when the read went stale (rows
    already written stay valid: each was checked in its own transaction); ``unknown``: `core.lapsed`."""
    _, states = ledger()
    written = sum(retire(s.id, "stale", current=current) for s in core.lapsed(states, live, board=board, unknown=unknown))
    for item in live.values():
        if item.asks:
            try:
                written += propose(item.slot, item.facts, item.proposal, current=current)[1]
            except RequestRefused as exc:
                if exc.code not in ("conflict", "invalid_request"):
                    raise
                # conflict: another open question already holds this obligation; an unusable one stays an ordinary item
                logger.warning("factonio decision request for %s not opened: %s", item.kind, exc.message)
    return written


# --- the owner's choice -------------------------------------------------------------------------------------------


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def refuse_unproven(caller: Caller, support: Mapping[str, Mapping[str, Any]], proof: Optional[Interaction]) -> None:
    """``403`` before any body or target is read: a worker, agent, automated or unsupported caller, or a request
    without the host's own confirmation."""
    verdict = caller_verdict(caller, support)
    if not verdict.allowed:
        raise RequestRefused("forbidden", verdict.reason)
    if proof is None:
        raise RequestRefused("forbidden", "The host holds no confirmation of this choice.")


def submit_choice(request_id: str, body: Any, caller: Caller, support: Mapping[str, Mapping[str, Any]], *,
                  principal: Optional[Principal], proof: Optional[Interaction], governing: Callable[[], Live],
                  now: Callable[[], datetime] = _utc_now) -> tuple[dict[str, Any], int]:
    """``POST /v2/decision-requests/{id}/choices``: ``({request, receipt, replayed}, status)`` with 201 for a new
    choice and 200 for an identical authorized replay. ``proof`` must be ``principal``'s own confirmation of exactly
    this submission, checked for a replay too; a new choice consumes it in the transaction that writes the receipt.
    ``governing`` reads the current records."""
    refuse_unproven(caller, support, proof)
    with _refusals(_UNCHECKED):
        parsed = core.parse_choice(body)
        check = interaction_verdict(proof, principal, request_id=request_id, version=parsed.version,
                                    choice=parsed.choice, inputs=parsed.inputs, now=now())
        if proof is None or principal is None or not check.allowed or principal.surface != caller.surface:
            raise core.Invalid("forbidden", check.reason or "The confirmation was given on another surface.")
        used = fingerprint(proof.proof_id)
        governing()  # warms the read models, so the read inside the write lock is short
        seen: list[dict[str, Any]] = []
        live: dict[str, core.Governing] = {}
        bound: dict[str, Any] = {}

        def claim(conn: sqlite3.Connection) -> Optional[str]:
            seen[:] = store.rows_in(conn)  # the whole ledger: a Revisit must not reopen beside another open question
            live.clear()
            live.update(governing())
            states = core.states_of(seen)
            state = _ruled(states, request_id, live)
            core.admit(state, parsed)
            if any(r["evidence"].get("proof") == used for s in states for r in s.receipts):
                raise core.Invalid("forbidden", "This confirmation was already used.")
            bound.update(proposal_id=str(state.proposal["id"]), item=str(state.asks_about[0]))
            return None

        def last_check() -> Mapping[str, Any]:
            item = bound["item"]
            if governing().get(item) != live.get(item):
                raise core.Invalid("stale_snapshot", core.RETIREMENTS["stale"])
            return {"evidence": {**stored, "proposal_id": bound["proposal_id"], "proof": used, "inputs": {
                k: barrier_text(v) for k, v in parsed.inputs.items()}}}

        stored = {"request_id": request_id, "version": parsed.version, "choice": parsed.choice,
                  "surface": caller.surface}
        row, status = store.append(
            core.CHOICE_DECISION, stored, existing=claim, actor="cli" if caller.surface == "cli" else "human",
            phase=core.PHASE, why="Owner choice on a decision request.", idempotency_key=parsed.idempotency_key,
            request_evidence={**stored, "inputs": dict(parsed.inputs), "owner": fingerprint(principal.owner)},
            late=last_check)
    replayed = status == "replayed"
    shown = _after_choice(request_id, [*seen, row] if not replayed else None, governing if replayed else lambda: live)
    return ({"request": shown, "receipt": core.public_receipt(row), "replayed": replayed}, 200 if replayed else 201)


def _after_choice(request_id: str, rows: Optional[list[dict[str, Any]]], governing: Callable[[], Live]
                  ) -> Optional[dict[str, Any]]:
    """The request after a committed choice, ``None`` when it cannot be read back now: the receipt stands anyway."""
    try:
        states = core.states_of(store.read_rows() if rows is None else rows)
        return core.public_detail(_ruled(states, request_id, governing()), None, _running())
    except (*_STORE_ERRORS, core.Invalid, RequestRefused):
        return None


# --- effect steps ------------------------------------------------------------------------------------------------

_ACTIVE: set[tuple[str, str]] = set()  # steps this process is performing right now: the only proof of ongoing work
_ACTIVE_LOCK = threading.Lock()


def _running() -> frozenset[tuple[str, str]]:
    with _ACTIVE_LOCK:
        return frozenset(_ACTIVE)


@dataclass(frozen=True)
class EffectOutcome:
    outcome: str  # confirmed | refused | failed | uncertain: always what the ledger holds
    performed: bool  # this call ran the step (never more than once per receipt and step)


def run_effect_once(receipt_id: str, step: str, perform: Callable[[], str], readback: Callable[[], Optional[str]],
                    governing: Callable[[], Live]) -> EffectOutcome:
    """Run one authorized effect step of a receipt at most once. The first caller claims it durably and performs it;
    every other caller, and a retry after an interruption, only reconciles through ``readback``. All of them return
    the first terminal result the ledger stored, whoever observed it; until one exists the step is ``uncertain``."""
    begun, settled = _claim_step(receipt_id, step, governing)
    if settled is not None:
        return EffectOutcome(settled, False)
    return EffectOutcome(_settle(receipt_id, step, _perform(receipt_id, step, perform) if begun else readback()), begun)


def _receipt_state(rows: list[dict[str, Any]], receipt_id: str) -> core.RequestState:
    state = next((s for s in core.states_of(rows) if any(r["id"] == receipt_id for r in s.receipts)), None)
    if state is None:
        raise core.Invalid("not_found", "No such receipt.")
    return state


def _claim_step(receipt_id: str, step: str, governing: Callable[[], Live]) -> tuple[bool, Optional[str]]:
    """``(begun, settled outcome)``: ``begun`` only for the one caller whose intent row was written. A new claim needs
    `core.authorize_step`; an already begun step can always be reconciled, on its own receipt and revision."""
    seen: dict[str, Any] = {}

    def claim(conn: sqlite3.Connection) -> Optional[str]:
        state = _receipt_state(store.rows_in(conn), receipt_id)
        result, intent = (core.effect_row(state, receipt_id, step, p) for p in ("result", "intent"))
        seen.update(request_id=state.id, settled=None if result is None else str(result["evidence"]["outcome"]))
        if intent is None:
            core.authorize_step(state, receipt_id, step, governing().get(str(state.asks_about[0])))
        return None if intent is None else str(intent["id"])

    row = {"receipt_id": receipt_id, "step": step, "phase": "intent"}
    with _refusals():
        _, status = store.append(core.EFFECT_DECISION, row, existing=claim, actor=core.SYSTEM_ACTOR, phase=core.PHASE,
                                 why="Decision request effect step started.",
                                 late=lambda: {"evidence": {**row, "request_id": seen["request_id"]}})
    return status == "written", seen["settled"]


def _perform(receipt_id: str, step: str, perform: Callable[[], str]) -> Optional[str]:
    with _ACTIVE_LOCK:
        _ACTIVE.add((receipt_id, step))
    try:
        return perform()
    except Exception:
        return None  # it may have happened: later calls reconcile by readback only
    finally:
        with _ACTIVE_LOCK:
            _ACTIVE.discard((receipt_id, step))


def _settle(receipt_id: str, step: str, observed: Optional[str]) -> str:
    """Record what was ``observed`` and return what the ledger holds: the first terminal result, else ``uncertain``
    (recorded once, so a refresh keeps the warning). An observation that could not be stored proves nothing."""
    phase = "result" if observed in core.SETTLED else "uncertain"
    outcome = str(observed) if phase == "result" else "uncertain"
    seen: dict[str, str] = {}

    def existing(conn: sqlite3.Connection) -> Optional[str]:
        state = _receipt_state(store.rows_in(conn), receipt_id)
        seen["request_id"] = state.id
        found = core.effect_row(state, receipt_id, step, "result") or core.effect_row(state, receipt_id, step, phase)
        return None if found is None else str(found["id"])

    row = {"receipt_id": receipt_id, "step": step, "phase": phase, "outcome": outcome}
    try:
        stored, _ = store.append(core.EFFECT_DECISION, row, existing=existing, actor=core.SYSTEM_ACTOR,
                                 phase=core.PHASE, why="Decision request effect step observed.", result=outcome,
                                 late=lambda: {"evidence": {**row, "request_id": seen["request_id"]}})
    except _STORE_ERRORS:
        return "uncertain"
    return str(stored["evidence"]["outcome"])
