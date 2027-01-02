"""Disposable decision-host probes are owner observations, never owner decisions."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from . import IdempotencyConflictError, log_decision_once, new_decision_id, query_decisions_in_append_order, note_key_used

PROBE_DECISION = "decision_host_probe"
RESERVATION_DECISION = "decision_host_reservation"
CHOICE_DECISION = "decision_host_choice"
CONTINUATION_DECISION = "decision_host_continuation"
PROBE_SCHEMA_VERSION = 1
PHASE = "decision_host"
OWNER_ACTORS = ("cli", "human")
Row = dict[str, Any]
OpeningCheck = Callable[[Mapping[str, Any]], bool]
ReservationCheck = Callable[[list[Row]], bool]
_NAMES = (PROBE_DECISION, RESERVATION_DECISION, CHOICE_DECISION, CONTINUATION_DECISION)


class ProbeChoiceConflict(ValueError):
    """The probe was already claimed, changed or expired."""


def _receipt(row: Row) -> Row:
    # The probe protocol names its requests and receipts with d_ ids, not event links.
    if not isinstance(row["evidence"], dict) or row["evidence"].get("recorded_by") not in OWNER_ACTORS:
        raise sqlite3.DatabaseError("A probe receipt is unreadable.")
    evidence = dict(row["evidence"])
    surface = evidence.pop("recorded_by")
    return dict(row, id="d_" + row["id"][2:], actor=surface, evidence=evidence)


def genuine(row: Mapping[str, Any]) -> bool:
    return row.get("phase") == PHASE and row.get("actor") in OWNER_ACTORS


def _receipts(rows: list[Row]) -> list[Row]:
    return [_receipt(r) for r in rows if r["decision"] in _NAMES and r["phase"] == PHASE and r["actor"] == "owner"]


def _write(name: str, actor: str, why: str, evidence: Mapping[str, Any], **fields: Any) -> tuple[Row, bool]:
    if actor not in OWNER_ACTORS:
        raise ValueError("Only the owner can operate a probe.")
    row, status = log_decision_once(name, actor=actor, phase=PHASE, why=why, evidence={**evidence, "recorded_by": actor}, **fields)
    receipt = _receipt(row)
    if status == "replayed" and _probe_id(receipt) != evidence.get("probe_id"):
        raise sqlite3.DatabaseError("A probe receipt is unreadable.")
    return receipt, status == "replayed"


def open_probe(evidence: Mapping[str, Any], *, actor: str) -> Row:
    identity = "e_" + new_decision_id()[2:]
    return _write(PROBE_DECISION, actor, "Disposable decision-host probe opened by the owner.",
                  {**evidence, "schema": PROBE_SCHEMA_VERSION, "probe_id": "d_" + identity[2:]}, row_id=identity)[0]


def _probe_id(row: Row) -> Any:
    return row["evidence"].get("probe_id")


def _opening(found: list[Row], probe_id: str) -> Row | None:
    probe = next((r for r in found if r["decision"] == PROBE_DECISION and r["id"] == probe_id), None)
    if probe and _probe_id(probe) != probe_id:
        raise sqlite3.DatabaseError("A probe opening is unreadable.")
    return probe


def read_probe(probe_id: str) -> Row | None:
    found = _receipts(query_decisions_in_append_order(_NAMES, workstream="factory"))
    probe = _opening(found, probe_id)
    if probe is None:
        return None
    rows = [r for r in found if _probe_id(r) == probe_id]
    choice = next((r for r in rows if r["decision"] == CHOICE_DECISION), None)
    unknown = choice is None and any(r["decision"] == CHOICE_DECISION and not isinstance(_probe_id(r), str) for r in found)
    outcome = None if choice is None else next(
        (r for r in rows if r["decision"] == CONTINUATION_DECISION and r["evidence"].get("receipt_id") == choice["id"]), None)
    reservations = [r for r in found if r["decision"] == RESERVATION_DECISION and
                    (_probe_id(r) == probe_id or not isinstance(_probe_id(r), str))]
    return dict(probe=probe, reservations=reservations, choice=choice, choice_unknown=unknown, continuation=outcome)


def _claim(probe_id: str, expires_at: str, now: Callable[[], datetime], still_current: OpeningCheck | None,
           reservation: ReservationCheck | None, attempts: tuple[str, ...] = ()) -> Callable[[list[Row]], None]:
    """Recheck the opening and the one reservation inside the append transaction."""
    def existing(rows: list[Row]) -> None:
        found = _receipts(rows)
        opening = _opening(found, probe_id)
        if not opening or opening["is_superseded"] or still_current and not still_current(opening):
            raise ProbeChoiceConflict("This probe changed before the choice was recorded.")
        if any(r["decision"] == CHOICE_DECISION and _probe_id(r) == probe_id for r in found):
            raise ProbeChoiceConflict("This probe already has an owner choice.")
        if reservation is not None:
            if any(not isinstance(_probe_id(r), str) for r in found if r["decision"] in (CHOICE_DECISION, RESERVATION_DECISION)):
                raise sqlite3.DatabaseError("A probe receipt is unreadable.")
            held = [r for r in found if r["decision"] == RESERVATION_DECISION]
            if not reservation([{"id": r["id"], "evidence": r["evidence"]} for r in held if _probe_id(r) == probe_id]):
                raise ProbeChoiceConflict("This test's only attempt is not available to this request.")
            if attempts and (any(map(note_key_used, attempts)) or any(r["evidence"].get("attempt") in attempts for r in held)):
                raise ProbeChoiceConflict("This attempt key was already used.")
        if now() >= datetime.fromisoformat(expires_at):
            raise ProbeChoiceConflict("This probe expired before the choice was recorded.")
    return existing


def reserve_attempt(probe_id: str, evidence: Mapping[str, Any], *, expires_at: str, now: Callable[[], datetime],
                    still_current: OpeningCheck, plain: str) -> Row:
    claim = _claim(probe_id, expires_at, now, still_current, lambda held: not held, (evidence["attempt"], plain))
    return _write(RESERVATION_DECISION, "human", "Reserved the one attempt on a Desktop test.",
                  {**evidence, "probe_id": probe_id}, existing=claim)[0]


def record_choice(probe_id: str, evidence: Mapping[str, Any], *, expires_at: str, actor: str, idempotency_key: Any,
                  now: Callable[[], datetime], still_current: OpeningCheck | None = None,
                  reservation: ReservationCheck | None = None) -> tuple[Row, bool]:
    if idempotency_key is None:
        raise ValueError("idempotency_key is required")
    try:
        return _write(CHOICE_DECISION, actor, "Owner choice on a disposable decision-host probe.",
                      {**evidence, "probe_id": probe_id}, idempotency_key=idempotency_key,
                      existing=_claim(probe_id, expires_at, now, still_current, reservation))
    except IdempotencyConflictError as exc:
        raise ProbeChoiceConflict(str(exc)) from None


def record_continuation(probe_id: str, receipt: Mapping[str, Any], *, accepted: bool) -> Row:
    return _write(CONTINUATION_DECISION, str(receipt["actor"]), "Fixed continuation notice for a decision-host probe choice.",
                  {"probe_id": probe_id, "receipt_id": str(receipt["id"]), "accepted": accepted},
                  result="accepted" if accepted else "not_delivered")[0]
