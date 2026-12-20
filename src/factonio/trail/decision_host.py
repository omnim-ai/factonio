"""Disposable decision-host probes on the Decision Trail (Config & Storage).

A probe is a harmless owner-opened question whose only effects are its own Trail rows: the opening
``decision_host_probe``, at most one owner ``decision_host_choice`` and the ``decision_host_continuation`` outcome of
the fixed notice sent to the session the owner named. All three names are reserved system decisions, so no note,
agent tool or ``POST /trail/decisions`` can forge or supersede one. The choice is appended once per probe inside one
``BEGIN IMMEDIATE`` transaction; a replay of the same idempotency key returns the original receipt.

``decision_host_owner_chat`` rows enroll (or revoke) one private owner chat from the human CLI, stored only as the
digest of its platform and sender id; the newest row per digest decides.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from . import (
    IdempotencyConflictError,
    log_decision,
    log_decision_once,
    new_decision_id,
    query_decisions_in_append_order,
)

PROBE_DECISION = "decision_host_probe"
CHOICE_DECISION = "decision_host_choice"
CONTINUATION_DECISION = "decision_host_continuation"
OWNER_CHAT_DECISION = "decision_host_owner_chat"
PROBE_SCHEMA_VERSION = 1


class ProbeChoiceConflict(ValueError):
    """The probe already has an owner choice, or it expired before this one committed."""


def open_probe(evidence: Mapping[str, Any], *, actor: str, db_path: Optional[Path] = None) -> dict[str, Any]:
    """Append one ``decision_host_probe`` row whose id is the probe id (stamped into its evidence as ``probe_id``)."""
    probe_id = new_decision_id()
    row, _ = log_decision_once(PROBE_DECISION, existing=lambda _conn: None, actor=actor, phase="decision_host",
                               row_id=probe_id, why="Disposable decision-host probe opened by the owner.",
                               evidence={**evidence, "schema": PROBE_SCHEMA_VERSION, "probe_id": probe_id},
                               db_path=db_path)
    return row


def _probe_id(row: Mapping[str, Any]) -> Any:
    evidence = row.get("evidence")
    return evidence.get("probe_id") if isinstance(evidence, Mapping) else None


def read_probe(probe_id: str, *, db_path: Optional[Path] = None) -> Optional[dict[str, Any]]:
    """``{probe, choice, continuations}`` of ``probe_id`` from one read snapshot, else ``None``. Read-only: a missing
    store is ``None``; an unreadable one raises."""
    rows = [r for r in query_decisions_in_append_order((PROBE_DECISION, CHOICE_DECISION, CONTINUATION_DECISION),
                                                       workstream="", db_path=db_path) if _probe_id(r) == probe_id]
    probes = [r for r in rows if r["decision"] == PROBE_DECISION and r["id"] == probe_id]
    if not probes:
        return None
    choices = [r for r in rows if r["decision"] == CHOICE_DECISION]
    return {"probe": probes[0], "choice": choices[0] if choices else None,
            "continuations": [r for r in rows if r["decision"] == CONTINUATION_DECISION]}


def _choice_exists(conn: sqlite3.Connection, probe_id: str) -> bool:
    return conn.execute("SELECT 1 FROM decisions WHERE decision = ? AND json_extract(evidence_json, '$.probe_id') = ? "
                        "LIMIT 1", (CHOICE_DECISION, probe_id)).fetchone() is not None


def _claim(probe_id: str, expires_at: str, now: Callable[[], datetime]) -> Callable[[sqlite3.Connection], None]:
    """The in-transaction once-only check: an existing choice or an expired probe writes nothing."""
    def existing(conn: sqlite3.Connection) -> None:
        if _choice_exists(conn, probe_id):
            raise ProbeChoiceConflict("This probe already has an owner choice.")
        if now() >= datetime.fromisoformat(expires_at):
            raise ProbeChoiceConflict("This probe expired before the choice was recorded.")
    return existing


def record_choice(probe_id: str, evidence: Mapping[str, Any], *, expires_at: str, actor: str, idempotency_key: str,
                  now: Callable[[], datetime], db_path: Optional[Path] = None) -> tuple[dict[str, Any], bool]:
    """Append the probe's one ``decision_host_choice`` receipt: ``(row, replayed)``. A committed ``idempotency_key``
    with the same request replays its receipt; a changed request with that key, an existing choice or an expired
    probe is `ProbeChoiceConflict`; a malformed key is ``ValueError``. Every refusal writes nothing."""
    try:
        row, status = log_decision_once(
            CHOICE_DECISION, existing=_claim(probe_id, expires_at, now), actor=actor, phase="decision_host",
            why="Owner choice on a disposable decision-host probe.", evidence={**evidence, "probe_id": probe_id},
            idempotency_key=idempotency_key, db_path=db_path)
    except IdempotencyConflictError as exc:
        raise ProbeChoiceConflict(str(exc)) from None
    return row, status == "replayed"


def record_continuation(probe_id: str, receipt_id: str, *, accepted: Optional[bool], summary: str,
                        db_path: Optional[Path] = None) -> dict[str, Any]:
    """Append the outcome of the fixed continuation notice for ``receipt_id`` (``accepted``: the host accepted it;
    never proof that the session acted on it; ``None``: the outcome was lost and is unknown) and of the chat
    summary's in-place update (``summary``)."""
    return log_decision(CONTINUATION_DECISION, actor="orchestrator", phase="decision_host",
                        why="Fixed continuation notice for a decision-host probe choice.",
                        evidence={"probe_id": probe_id, "receipt_id": receipt_id, "accepted": accepted,
                                  "summary": summary},
                        result={True: "accepted", None: "unknown"}.get(accepted, "not_delivered"), db_path=db_path)


def owner_chats(*, db_path: Optional[Path] = None) -> frozenset[str]:
    """The digests of the currently enrolled owner chats (read-only; a missing store has none)."""
    latest: dict[str, bool] = {}
    for row in query_decisions_in_append_order((OWNER_CHAT_DECISION,), workstream="", db_path=db_path):
        evidence = row.get("evidence")
        if isinstance(evidence, Mapping) and isinstance(evidence.get("chat"), str):
            latest[evidence["chat"]] = evidence.get("enrolled") is True
    return frozenset(chat for chat, enrolled in latest.items() if enrolled)


def set_owner_chat(chat_digest: str, *, enrolled: bool, db_path: Optional[Path] = None) -> dict[str, Any]:
    """Append one owner enrollment (``enrolled``) or revocation of the chat ``chat_digest``."""
    return log_decision(OWNER_CHAT_DECISION, actor="cli", phase="decision_host",
                        why="Owner " + ("enrolled" if enrolled else "revoked") + " a private decision-host chat.",
                        evidence={"chat": chat_digest, "enrolled": enrolled}, db_path=db_path)
