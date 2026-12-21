"""Decision Requests (Domain Operations): propose and reconcile asks, record owner choices once, retire stale or
resolved asks, run each effect step at most once, and read safe snapshots and details.

Every write runs its check inside the Trail's ``BEGIN IMMEDIATE`` transaction (`trail.decision_requests.append`), so
a CLI, a Dashboard tab and a Desktop window racing on one request serialize: exactly one choice wins each version,
a different key never wins an already claimed version, and an identical authorized retry returns its original receipt
(``replayed``) without a second effect. Callers are authorized first (`verification.decision_host.caller_verdict`,
before any target is read) and the explicit owner intent must bind the exact request, revision, terms, version,
choice and inputs. Store failures fail closed (``store_unavailable``); public text is redacted.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Sequence

from ..foundation.vocabulary import barrier_text
from ..trail import decision_requests as store
from ..verification import decision_requests as core
from ..verification.decision_host import Caller, caller_verdict, intent_verdict

_STATUS = {"forbidden": 403, "invalid_request": 422, "not_found": 404, "stale_snapshot": 409, "conflict": 409,
           "store_unavailable": 503}
UNAVAILABLE = "Decision requests are unavailable because their store could not be read; nothing was recorded."
_UNCHECKED = ("The decision store is unavailable, so this choice could not be checked or recorded now; an earlier "
              "submission of it may already be recorded. Read the request again before choosing.")
_NOT_FOUND = "No such decision request."
Governing = Mapping[str, core.Governing]  # `projections.inbox.governing` of one global inbox read


class RequestRefused(Exception):
    """A refused decision-request operation: nothing was written. ``status`` follows the public error contract."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = _STATUS[code], code, message

    def detail(self) -> dict[str, Any]:
        return {"detail": {"code": self.code, "message": self.message}}


def _refused(exc: core.Invalid) -> RequestRefused:
    return RequestRefused(exc.code, exc.message)


def _fold_or_404(rows: Sequence[Mapping[str, Any]], request_id: str) -> core.RequestState:
    state = core.fold(rows, request_id)
    if state is None:
        raise core.Invalid("not_found", _NOT_FOUND)
    return state


def _ruled(rows: Sequence[Mapping[str, Any]], request_id: str, live: Governing) -> core.RequestState:
    """The request folded from the whole ledger ``rows`` as the live inbox and its other questions govern it."""
    return core.govern(_fold_or_404(rows, request_id), live, _states(rows))


def propose(slot: Any, facts: Any, proposal: Any) -> tuple[dict[str, Any], bool]:
    """Reconcile one ask from its trusted ``slot`` and ``facts`` and a proposal (data only): ``(summary, created)``.
    An identical proposal (same generation and terms) is the existing ask; changed evidence, policy, scope,
    revision, round or consequences append a new revision that retires the old controls everywhere."""
    try:
        canonical = core.validate_slot(slot)
        kind = core.KINDS[canonical["kind"]]
        trusted, data = core.validate_facts(kind, facts), core.validate_proposal(kind, proposal)
    except core.Invalid as exc:
        raise _refused(exc) from None
    rid = core.request_id(canonical)
    digest = core.proposal_terms_digest(canonical, trusted, data)
    seen: list[dict[str, Any]] = []

    def existing(conn: sqlite3.Connection) -> Optional[str]:
        everything = store.rows_in(conn)
        seen[:] = [r for r in everything if isinstance(r["evidence"], dict) and r["evidence"].get("request_id") == rid]
        if core.occupied(_states(everything), rid, (trusted["item_id"], trusted["generation"])):
            raise core.Invalid("conflict", core.TAKEN)  # one served item generation, one open question
        state = core.fold(seen, rid)
        return str(state.proposal["id"]) if state is not None and core.same_terms(
            state, trusted["generation"], digest) else None

    evidence = {"request_id": rid, "slot": canonical, "generation": trusted["generation"], "terms_digest": digest,
                "facts": core.redacted(trusted), "proposal": core.redacted(data)}
    try:
        row, status = store.append(core.PROPOSAL_DECISION, evidence, existing=existing, actor=core.SYSTEM_ACTOR,
                                   phase=core.PHASE, why="Decision request proposed.")
    except core.Invalid as exc:
        raise _refused(exc) from None
    except (sqlite3.Error, OSError):
        raise RequestRefused("store_unavailable", UNAVAILABLE) from None
    rows = seen if status == "existing" else [*seen, row]
    return core.public_summary(_fold_or_404(rows, rid)), status == "written"


def retire(request_id: str, reason: str) -> Optional[dict[str, Any]]:
    """Retire the open current revision as ``resolved`` or ``stale`` (it leaves every count and action, keeping a
    safe explanation); ``None`` when it is not open. Idempotent."""
    if reason not in core.RETIREMENTS:
        raise RequestRefused("invalid_request", "reason must be resolved or stale.")
    target: dict[str, Any] = {}

    def existing(conn: sqlite3.Connection) -> Optional[str]:
        state = core.fold(store.rows_in(conn, request_id), request_id)
        if state is None or not state.open:
            raise core.Invalid("not_found", "No open revision to retire.")
        target["proposal_id"] = str(state.proposal["id"])
        return None

    try:
        row, _ = store.append(core.RETIRED_DECISION, {"request_id": request_id, "reason": reason},
                              existing=existing, actor=core.SYSTEM_ACTOR, phase=core.PHASE,
                              why=core.RETIREMENTS[reason], late=lambda: {"evidence": {
                                  "request_id": request_id, "reason": reason, **target}})
    except core.Invalid:
        return None
    except (sqlite3.Error, OSError):
        raise RequestRefused("store_unavailable", UNAVAILABLE) from None
    return row


def _authorized(caller: Caller, support: Mapping[str, Mapping[str, Any]]) -> None:
    verdict = caller_verdict(caller, support)
    if not verdict.allowed:
        raise RequestRefused("forbidden", verdict.reason)


def _governing(read: Callable[[], Governing]) -> Governing:
    """The live inbox the request is checked against: unreadable is ``store_unavailable``, never an empty inbox."""
    try:
        return read()
    except (sqlite3.Error, OSError):
        raise RequestRefused("store_unavailable", UNAVAILABLE) from None


def prepare_intent(request_id: str, body: Any, caller: Caller, support: Mapping[str, Mapping[str, Any]],
                   governing: Callable[[], Governing]) -> dict[str, Any]:
    """``POST /v2/decision-requests/{id}/intents``: ``{request_id, version, choice, intent}``, the binding intent of
    one served choice with exactly the final ``inputs`` the owner typed (``{version, choice, inputs}``). It checks
    the caller first and the choice as `submit_choice` would, and records nothing: the intent binds, it never
    authorizes."""
    _authorized(caller, support)
    try:
        parsed = core.parse_choice(body, keyed=False)
        live = _governing(governing)
        state = _ruled(store.read_rows(), request_id, live)
        intent = core.prepared_intent(state, parsed, caller.surface)
    except core.Invalid as exc:
        raise _refused(exc) from None
    except (sqlite3.Error, OSError):
        raise RequestRefused("store_unavailable", UNAVAILABLE) from None
    return {"request_id": request_id, "version": parsed.version, "choice": parsed.choice, "intent": intent}


def submit_choice(request_id: str, body: Any, caller: Caller, support: Mapping[str, Mapping[str, Any]], *,
                  intent: Optional[str], governing: Callable[[], Governing]) -> tuple[dict[str, Any], int]:
    """``POST /v2/decision-requests/{id}/choices``: ``({request, receipt, replayed}, status)`` with 201 for a new
    choice and 200 for an identical authorized replay. An unauthorized caller is refused before the target is read.
    ``governing`` reads the live inbox just before the claim; the claim re-reads the ledger inside the write.
    shortcut: the inbox is not part of the Trail transaction; dispositions have no effect, and a later Unit's
    effects revalidate at their own gate."""
    _authorized(caller, support)
    try:
        parsed = core.parse_choice(body)
    except core.Invalid as exc:
        raise _refused(exc) from None
    live = _governing(governing)
    seen: list[dict[str, Any]] = []
    bound: dict[str, str] = {}

    def claim(conn: sqlite3.Connection) -> Optional[str]:
        seen[:] = store.rows_in(conn)  # the whole ledger: a Revisit must not reopen beside another open question
        state = _ruled(seen, request_id, live)
        core.admit(state, parsed)
        check = intent_verdict(intent, core.intent_terms(state, parsed.choice, parsed.inputs, caller.surface))
        if not check.allowed:
            raise core.Invalid("forbidden" if check.code == "intent_missing" else "stale_snapshot", check.reason)
        bound["proposal_id"] = str(state.proposal["id"])
        return None

    request = {"request_id": request_id, "version": parsed.version, "choice": parsed.choice,
               "inputs": dict(parsed.inputs)}
    stored = {"request_id": request_id, "version": parsed.version, "choice": parsed.choice, "surface": caller.surface}
    try:
        row, status = store.append(
            core.CHOICE_DECISION, stored, existing=claim, actor="cli" if caller.surface == "cli" else "human",
            phase=core.PHASE, why="Owner choice on a decision request.", idempotency_key=parsed.idempotency_key,
            request_evidence=request, late=lambda: {"evidence": {**stored, **bound, "inputs": {
                k: barrier_text(v) for k, v in parsed.inputs.items()}}})  # admitted: every input is a string
    except core.Invalid as exc:
        raise _refused(exc) from None
    except store.IdempotencyConflictError:
        raise RequestRefused("conflict", "This idempotency key was already used for a different choice.") from None
    except (sqlite3.Error, OSError):
        raise RequestRefused("store_unavailable", _UNCHECKED) from None
    replayed = status == "replayed"
    try:
        state = _ruled(store.read_rows() if replayed else [*seen, row], request_id, live)
    except (sqlite3.Error, OSError, core.Invalid):
        state = None  # committed: the receipt stands even when the request cannot be read back now
    return ({"request": None if state is None else core.public_detail(state, caller.surface),
             "receipt": core.public_receipt(row), "replayed": replayed}, 200 if replayed else 201)


def read_request(request_id: str, governing: Callable[[], Governing], audience: Optional[str] = None
                 ) -> dict[str, Any]:
    """``GET /v2/decision-requests/{id}``: ``{request}`` with its full safe detail as the live inbox governs it (for
    an ``audience`` surface, the served intents), including a closed or retired request's explanation and receipts.
    Read-only."""
    live = _governing(governing)
    try:
        return {"request": core.public_detail(_ruled(store.read_rows(), request_id, live), audience)}
    except core.Invalid as exc:
        raise _refused(exc) from None
    except (sqlite3.Error, OSError):
        raise RequestRefused("store_unavailable", UNAVAILABLE) from None


def _states(rows: Sequence[Mapping[str, Any]]) -> list[core.RequestState]:
    """Every request folded from the whole ledger ``rows``, in the order of their last lifecycle moves."""
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        if core.genuine(row):
            groups.setdefault(str(row["evidence"].get("request_id")), []).append(row)
    order = {str(row["id"]): n for n, row in enumerate(rows)}
    folded = (core.fold(group, rid) for rid, group in groups.items())
    return sorted((s for s in folded if s is not None), key=lambda s: order[s.moved_id])


def ledger() -> tuple[str, list[core.RequestState]]:
    """``(watermark, states)``: every request folded from one read of the whole ledger (never a window), for the
    inbox to govern and count. Read-only; an unreadable store is ``store_unavailable``, never an empty ledger."""
    try:
        rows = store.read_rows()
    except (sqlite3.Error, OSError):
        raise RequestRefused("store_unavailable", UNAVAILABLE) from None
    return core.snapshot_version(rows), _states(rows)


@dataclass(frozen=True)
class EffectOutcome:
    outcome: str  # confirmed | refused | failed | uncertain
    performed: bool  # this call ran the step (never more than once per receipt and step)


def run_effect_once(receipt_id: str, step: str, perform: Callable[[], str],
                    readback: Callable[[], Optional[str]]) -> EffectOutcome:
    """Run one durable effect step of a receipt at most once. A settled step returns its recorded outcome; a step
    whose intent committed without a result (an interruption) is reconciled from ``readback`` only, never
    performed again, and stays ``uncertain`` when readback cannot tell."""
    begun, request_id, settled = _claim_step(receipt_id, step)
    if settled is not None:
        return EffectOutcome(settled, False)
    outcome = _attempt(perform) if begun else readback()
    if outcome not in core.EFFECT_OUTCOMES or outcome == "uncertain":
        return EffectOutcome("uncertain", begun)
    _settle(receipt_id, step, request_id, outcome)
    return EffectOutcome(outcome, begun)


def _claim_step(receipt_id: str, step: str) -> tuple[bool, str, Optional[str]]:
    """``(begun, request_id, settled outcome)``: ``begun`` only for the one caller whose intent row was written."""
    seen: dict[str, Any] = {}

    def claim(conn: sqlite3.Connection) -> Optional[str]:
        rows = store.rows_in(conn)
        receipt = next((r for r in rows if r["id"] == receipt_id and r["decision"] == core.CHOICE_DECISION
                        and core.genuine(r)), None)
        if receipt is None:
            raise core.Invalid("not_found", "No such receipt.")
        seen["request_id"] = receipt["evidence"].get("request_id")
        seen["settled"] = core.effect_result(rows, receipt_id, step)
        return core.effect_intent_id(rows, receipt_id, step)

    intent = {"receipt_id": receipt_id, "step": step, "phase": "intent"}
    try:
        _, status = store.append(core.EFFECT_DECISION, intent, existing=claim, actor=core.SYSTEM_ACTOR,
                                 phase=core.PHASE, why="Decision request effect step started.",
                                 late=lambda: {"evidence": {**intent, "request_id": seen["request_id"]}})
    except core.Invalid as exc:
        raise _refused(exc) from None
    except (sqlite3.Error, OSError):
        raise RequestRefused("store_unavailable", UNAVAILABLE) from None
    return status == "written", str(seen["request_id"]), seen["settled"]


def _attempt(perform: Callable[[], str]) -> str:
    try:
        return perform()
    except Exception:
        return "uncertain"  # it may have happened: no result row, so later calls reconcile by readback only


def _settle(receipt_id: str, step: str, request_id: str, outcome: str) -> None:
    def existing(conn: sqlite3.Connection) -> Optional[str]:
        rows = store.rows_in(conn)
        return core.effect_result_id(rows, receipt_id, step)

    store.append(core.EFFECT_DECISION, {"request_id": request_id, "receipt_id": receipt_id, "step": step,
                                        "phase": "result", "outcome": outcome},
                 existing=existing, actor=core.SYSTEM_ACTOR, phase=core.PHASE,
                 why="Decision request effect step settled.", result=outcome)
