"""Disposable decision-host probes on the Decision Trail (Config & Storage).

A probe is a harmless owner-opened question whose only effects are its own Trail rows: the opening
``decision_host_probe``, at most one owner ``decision_host_choice`` and the ``decision_host_continuation`` outcome of
the one attempt to queue a fixed notice for the session the owner named. A Desktop test also has at most one
``decision_host_reservation``, committed before its choice may be sent and never released, replaced or read back as a
new one. All four names are reserved system decisions, so no note, agent tool or ``POST /trail/decisions`` can forge or
supersede one. A previous Factonio sharing the Trail did not reserve them, so reads and the once-only claim count only `genuine` rows: phase ``decision_host`` under an owner actor, which
no generic writer of any version stores (its human routes keep a canonical phase; its agent tools stamp ``worker`` or
``orchestrator``). The choice is appended once per probe inside one ``BEGIN IMMEDIATE`` transaction; a replay of the
same idempotency key returns the original receipt.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from . import (
    IdempotencyConflictError,
    evidence_object,
    log_decision,
    log_decision_once,
    new_decision_id,
    query_decisions_in_append_order,
)

PROBE_DECISION = "decision_host_probe"
RESERVATION_DECISION = "decision_host_reservation"
CHOICE_DECISION = "decision_host_choice"
CONTINUATION_DECISION = "decision_host_continuation"
PROBE_SCHEMA_VERSION = 1
PHASE = "decision_host"
OWNER_ACTORS = ("cli", "human")
OpeningCheck = Callable[[Mapping[str, Any]], bool]
ReservationCheck = Callable[[list[dict[str, Any]]], bool]


class ProbeChoiceConflict(ValueError):
    """The probe already has an owner choice or another attempt, or it expired or changed before this one committed."""


def open_probe(evidence: Mapping[str, Any], *, actor: str, db_path: Optional[Path] = None) -> dict[str, Any]:
    """Append one ``decision_host_probe`` row whose id is the probe id (stamped into its evidence as ``probe_id``)."""
    probe_id = new_decision_id()
    row, _ = log_decision_once(PROBE_DECISION, existing=lambda _conn: None, actor=actor, phase=PHASE,
                               row_id=probe_id, why="Disposable decision-host probe opened by the owner.",
                               evidence={**evidence, "schema": PROBE_SCHEMA_VERSION, "probe_id": probe_id},
                               db_path=db_path)
    return row


def _probe_id(row: Mapping[str, Any]) -> Any:
    evidence = row.get("evidence")
    return evidence.get("probe_id") if isinstance(evidence, Mapping) else None


def genuine(row: Mapping[str, Any]) -> bool:
    """A row this module wrote: phase ``decision_host`` under an owner actor (never a previous writer's note)."""
    return row.get("phase") == PHASE and row.get("actor") in OWNER_ACTORS


def _names_no_probe(row: Mapping[str, Any]) -> bool:
    """Whether a row's evidence no longer says which probe it is about: it may be about any of them."""
    return not isinstance(_probe_id(row), str)


def _reserves(row: Mapping[str, Any], probe_id: str) -> bool:
    """Whether a reservation row holds ``probe_id``. One that no longer says which test it holds counts for each of
    them: an unreadable reservation is never an unreserved test."""
    return _probe_id(row) == probe_id or _names_no_probe(row)


def _require_named(opening: Mapping[str, Any], probe_id: str) -> None:
    if _probe_id(opening) != probe_id:
        raise sqlite3.DatabaseError("a stored decision-host opening is unreadable")


def read_probe(probe_id: str, *, db_path: Optional[Path] = None) -> Optional[dict[str, Any]]:
    """``{probe, reservations, choice, choice_unknown, continuation}`` of ``probe_id`` from one read snapshot, else
    ``None``: every `genuine` reservation that may hold it, its first `genuine` choice (``choice_unknown``: none names
    it, but one names no probe) and only that receipt's own notice outcome (``None`` when it was lost). Read-only: a
    missing store is ``None``; an unreadable one, or an opening that no longer names itself, raises."""
    found = [r for r in query_decisions_in_append_order(
        (PROBE_DECISION, RESERVATION_DECISION, CHOICE_DECISION, CONTINUATION_DECISION), workstream="", db_path=db_path)
        if genuine(r)]
    probe = next((r for r in found if r["decision"] == PROBE_DECISION and r["id"] == probe_id), None)
    if probe is None:
        return None
    _require_named(probe, probe_id)
    rows = [r for r in found if _probe_id(r) == probe_id]
    choice = next((r for r in rows if r["decision"] == CHOICE_DECISION), None)
    unknown = choice is None and any(r["decision"] == CHOICE_DECISION and _names_no_probe(r) for r in found)
    outcome = None if choice is None else next(
        (r for r in rows if r["decision"] == CONTINUATION_DECISION and r["evidence"].get("receipt_id") == choice["id"]),
        None)
    reservations = [r for r in found if r["decision"] == RESERVATION_DECISION and _reserves(r, probe_id)]
    return {"probe": probe, "reservations": reservations, "choice": choice, "choice_unknown": unknown,
            "continuation": outcome}


def _choice_exists(conn: sqlite3.Connection, probe_id: str) -> bool:
    """The in-transaction twin of `read_probe`'s choice: a `genuine` choice row for ``probe_id``."""
    marks = ", ".join("?" * len(OWNER_ACTORS))
    return conn.execute(f"SELECT 1 FROM decisions WHERE decision = ? AND phase = ? AND actor IN ({marks}) "
                        "AND json_extract(evidence_json, '$.probe_id') = ? LIMIT 1",
                        (CHOICE_DECISION, PHASE, *OWNER_ACTORS, probe_id)).fetchone() is not None


def _readable(conn: sqlite3.Connection, decision: str) -> list[dict[str, Any]]:
    """Every probe's `genuine` ``decision`` rows inside the transaction. One that names no probe is a store failure:
    it may be about the probe being written."""
    marks = ", ".join("?" * len(OWNER_ACTORS))
    stored = conn.execute(f"SELECT id, evidence_json FROM decisions WHERE decision = ? AND phase = ? AND actor IN ({marks})",
                          (decision, PHASE, *OWNER_ACTORS)).fetchall()
    rows = [{"id": row[0], "evidence": evidence_object(row[1])} for row in stored]
    if any(_names_no_probe(row) for row in rows):
        raise sqlite3.DatabaseError(f"a stored {decision} is unreadable")
    return rows


def _opening(conn: sqlite3.Connection, probe_id: str) -> Optional[dict[str, Any]]:
    """The in-transaction twin of `read_probe`'s opening, or ``None`` when it is gone or superseded. An
    unreadable one is a store failure."""
    row = conn.execute("SELECT phase, actor, evidence_json FROM decisions d WHERE id = ? AND decision = ? AND NOT EXISTS "
                       "(SELECT 1 FROM decisions s WHERE s.supersedes_id = d.id)", (probe_id, PROBE_DECISION)).fetchone()
    if row is None:
        return None
    opening = {"id": probe_id, "phase": row[0], "actor": row[1], "evidence": evidence_object(row[2])}
    if not genuine(opening):
        return None
    _require_named(opening, probe_id)
    return opening


def _claim(probe_id: str, expires_at: str, now: Callable[[], datetime], still_current: Optional[OpeningCheck],
           reservation: Optional[ReservationCheck]) -> Callable[[sqlite3.Connection], None]:
    """The in-transaction once-only check: an existing choice, reservations ``reservation`` does not accept, an
    opening ``still_current`` no longer accepts or an expired probe writes nothing. With ``reservation`` (a Desktop
    test) neither does any choice or reservation that cannot be read."""
    def existing(conn: sqlite3.Connection) -> None:
        if _choice_exists(conn, probe_id):
            raise ProbeChoiceConflict("This probe already has an owner choice.")
        if reservation is not None:
            _readable(conn, CHOICE_DECISION)
            if not reservation([r for r in _readable(conn, RESERVATION_DECISION) if _probe_id(r) == probe_id]):
                raise ProbeChoiceConflict("This test's only attempt is not available to this request.")
        if still_current is not None:
            opening = _opening(conn, probe_id)
            if opening is None or not still_current(opening):
                raise ProbeChoiceConflict("This probe changed before the choice was recorded.")
        if now() >= datetime.fromisoformat(expires_at):
            raise ProbeChoiceConflict("This probe expired before the choice was recorded.")
    return existing


def reserve_attempt(probe_id: str, evidence: Mapping[str, Any], *, expires_at: str, now: Callable[[], datetime],
                    still_current: OpeningCheck, db_path: Optional[Path] = None) -> dict[str, Any]:
    """Append the one ``decision_host_reservation`` of a Desktop test and return it: only the request that committed it
    gets a row. Any existing reservation or choice, a changed or expired opening, or an attempt key (``evidence``'s
    ``attempt``, its SHA-256) already used anywhere is `ProbeChoiceConflict` and writes nothing. The key stays free
    for the choice it leads to."""
    claim = _claim(probe_id, expires_at, now, still_current, lambda held: not held)

    def existing(conn: sqlite3.Connection) -> None:
        claim(conn)
        attempt = evidence["attempt"]
        used = conn.execute("SELECT 1 FROM decision_idempotency WHERE key_hash = ?", (attempt,)).fetchone()
        if used is not None or any(r["evidence"].get("attempt") == attempt for r in _readable(conn, RESERVATION_DECISION)):
            raise ProbeChoiceConflict("This attempt key was already used.")

    row, _ = log_decision_once(RESERVATION_DECISION, existing=existing, actor="human", phase=PHASE,
                               why="The one attempt on a Desktop test, reserved before its choice is sent.",
                               evidence={**evidence, "probe_id": probe_id}, db_path=db_path)
    return row


def record_choice(probe_id: str, evidence: Mapping[str, Any], *, expires_at: str, actor: str, idempotency_key: Any,
                  now: Callable[[], datetime], still_current: Optional[OpeningCheck] = None,
                  reservation: Optional[ReservationCheck] = None,
                  db_path: Optional[Path] = None) -> tuple[dict[str, Any], bool]:
    """Append the probe's one ``decision_host_choice`` receipt: ``(row, replayed)``. A committed ``idempotency_key``
    with the same request replays its receipt; a changed request with that key, an existing choice or an expired
    probe is `ProbeChoiceConflict`; a missing or malformed key is ``ValueError`` (the Trail's key is optional, the
    probe's is required). ``still_current`` re-checks the opening row, and ``reservation`` the reservations that may
    hold this test, inside the write transaction. Every refusal writes nothing."""
    if idempotency_key is None:  # `log_decision_once` validates every other key; only ``None`` would skip it
        raise ValueError("idempotency_key is required")
    try:
        row, status = log_decision_once(
            CHOICE_DECISION, existing=_claim(probe_id, expires_at, now, still_current, reservation), actor=actor,
            phase=PHASE, why="Owner choice on a disposable decision-host probe.", evidence={**evidence, "probe_id": probe_id},
            idempotency_key=idempotency_key, db_path=db_path)
    except IdempotencyConflictError as exc:
        raise ProbeChoiceConflict(str(exc)) from None
    return row, status == "replayed"


def record_continuation(probe_id: str, receipt: Mapping[str, Any], *, accepted: bool,
                        db_path: Optional[Path] = None) -> dict[str, Any]:
    """Append the outcome of the one attempt to queue the fixed continuation notice for ``receipt`` (``accepted``:
    the host accepted it, never proof that the session acted on it), under the receipt's own owner actor so it is
    `genuine`. A choice with no such row lost its outcome."""
    return log_decision(CONTINUATION_DECISION, actor=str(receipt["actor"]), phase=PHASE,
                        why="Fixed continuation notice for a decision-host probe choice.",
                        evidence={"probe_id": probe_id, "receipt_id": str(receipt["id"]), "accepted": accepted},
                        result="accepted" if accepted else "not_delivered", db_path=db_path)
