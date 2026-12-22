"""Independent proof of one owner choice (Pure Core): the host-held interaction a Decision Request needs.

A signed-in request shows who sent it, not that the owner confirmed these final inputs. The proof is an expiring,
single-use `Interaction` the trusted host holds for the signed-in owner, session and surface; Factonio compares it
with the arriving choice. A digest of the arriving body, an ordinary authenticated POST or any value a read served is
never one. A host that offers no such interaction leaves every choice disabled with a reason.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping, Optional

from .decision_host import ALLOWED, Verdict

NO_HOST = ("This Hermes host offers no protected confirmation of a choice and its final inputs, so decisions are "
           "read-only here.")
UNKNOWN_SURFACE = "The host did not identify the surface this request came from, so it cannot record decisions."


@dataclass(frozen=True)
class Principal:
    """Who the host authenticated for one request and the surface it attests (never taken from the request itself)."""

    owner: str
    session: str
    surface: str


@dataclass(frozen=True)
class Interaction:
    """One owner confirmation the host recorded: exactly these terms and final inputs, once, until ``expires_at``."""

    proof_id: str
    principal: Principal
    request_id: str
    version: str  # names one revision and one lifecycle state of it
    choice: str
    inputs: Mapping[str, Any]
    expires_at: datetime


def readiness(offered: bool, principal: Optional[Principal], support: Mapping[str, Mapping[str, Any]]) -> Optional[str]:
    """Why no choice can be made through this request (``None``: ready). Unknown is never ready."""
    if not offered:
        return NO_HOST
    entry = support.get(principal.surface) if principal is not None else None
    if entry is None:
        return UNKNOWN_SURFACE
    return None if entry.get("owner_input") is True else str(entry.get("reason") or "Owner input is unavailable.")


def interaction_verdict(proof: Optional[Interaction], principal: Optional[Principal], *, request_id: str, version: str,
                        choice: str, inputs: Mapping[str, Any], now: datetime) -> Verdict:
    """Whether ``proof`` is the signed-in ``principal``'s own unexpired confirmation of exactly this submission."""
    if proof is None or principal is None or not proof.proof_id:
        return Verdict(False, "proof_missing", "The host holds no confirmation of this choice.")
    if proof.principal != principal:
        return Verdict(False, "proof_session", "The confirmation belongs to another owner, session or surface.")
    if now >= proof.expires_at:
        return Verdict(False, "proof_expired", "The confirmation expired; review and confirm again.")
    if (proof.request_id, proof.version, proof.choice, dict(proof.inputs)) != (request_id, version, choice, dict(inputs)):
        return Verdict(False, "proof_mismatch", "The confirmation does not match this choice and its final inputs.")
    return ALLOWED


def fingerprint(value: str) -> str:
    """What the Trail stores of a proof or owner id: a digest, never the identifier itself."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
