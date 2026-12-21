"""The owner's dismissal of one exact rejected round (#639): append-only ``dismiss_rejection`` /
``undo_rejection_dismissal`` rows keyed by ``evidence.round_key``, their fold and the one guarded write.

Both names are reserved (`decisions.RESERVED_SYSTEM_DECISIONS`): no note, correction or agent tool can write or
supersede them; only the owner's `POST /v2/inbox/{item_id}/rejection` does, through `record_transition`. A dismissal
only moves an Inbox item: it is never a verdict, countersign, approval or gate input.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from datetime import timedelta
from typing import Any, NamedTuple, Optional

from ..foundation.vocabulary import REJECTION_DISMISSAL_DECISIONS, parse_iso
from . import decode_evidence, iso, log_decision_once, workstream_column  # the package facade: its stable surface

DISMISS_DECISION, UNDO_DECISION = REJECTION_DISMISSAL_DECISIONS
OPERATIONS: dict[str, str] = {"dismiss": DISMISS_DECISION, "undo": UNDO_DECISION}
RESULTS: dict[str, str] = {DISMISS_DECISION: "dismissed", UNDO_DECISION: "restored"}
INITIAL_VERSION = "initial"  # the version of a round no transition has touched yet
ROUND_KEY_RE = re.compile(r"\Ark_[0-9a-f]{32}\Z")


class RoundState(NamedTuple):
    version: str  # the newest transition's id, else `INITIAL_VERSION`
    dismissed: bool


UNTOUCHED = RoundState(INITIAL_VERSION, False)


class DismissalConflict(ValueError):
    """A stale ``version`` (another transition landed first) or an operation the round's state does not allow."""


class Transition(NamedTuple):
    round_key: str
    id: str
    decision: str
    prior: Optional[str]  # the version it follows; ``None``: the round's initial state
    ts: str


def transition_of(row: Mapping[str, Any]) -> Optional[Transition]:
    """The `Transition` of a well-formed owner transition row (``actor`` ``human``; a missing or non-text
    ``prior_id`` is ``None``: it follows the initial state), else ``None``."""
    evidence, rid = row.get("evidence"), row.get("id")
    if row.get("decision") not in REJECTION_DISMISSAL_DECISIONS or row.get("actor") != "human" \
            or not isinstance(evidence, Mapping) or not isinstance(rid, str) or not rid.strip():
        return None
    key, prior = evidence.get("round_key"), evidence.get("prior_id")
    if not isinstance(key, str) or not ROUND_KEY_RE.fullmatch(key):
        return None
    ts = row.get("ts")
    return Transition(key, rid, str(row["decision"]), prior if isinstance(prior, str) else None,
                      ts if isinstance(ts, str) else "")


def fold(rows: Iterable[Mapping[str, Any]]) -> dict[str, RoundState]:
    """``{round_key: RoundState}`` of each round's current transition, by the causal chain `record_transition`
    appends under the Trail write lock, never by row order: from the untouched round, the first transition (earliest
    ``ts``, the causal stamp the writer gives each successor; then id) whose ``prior_id`` names the current version
    (none for the initial state) and whose decision the state allows (dismiss an undismissed round, undo a dismissed
    one), then the next. First successor wins: a later row following an already-followed version (a duplicate
    dismissal or Undo, however it was stored) and any row off that chain change nothing, so a consumed version is
    never current again. The write guard (`record_transition`) and every read share this fold."""
    after: dict[str, dict[Optional[str], list[Transition]]] = {}
    found = (transition_of(row) for row in rows if isinstance(row, Mapping))
    for row in sorted((t for t in found if t is not None), key=lambda t: (t.ts, t.id)):
        after.setdefault(row.round_key, {}).setdefault(row.prior, []).append(row)
    out: dict[str, RoundState] = {}
    for key, successors in after.items():
        state, seen = UNTOUCHED, set[str]()
        while (step := next((t for t in successors.get(None if state.version == INITIAL_VERSION else state.version, ())
                             if (t.decision == DISMISS_DECISION) != state.dismissed), None)) is not None \
                and step.id not in seen:
            seen.add(step.id)
            state = RoundState(step.id, step.decision == DISMISS_DECISION)
        if state != UNTOUCHED:
            out[key] = state
    return out


def _current(conn: sqlite3.Connection, workstream: str, round_key: str) -> RoundState:
    col = workstream_column(conn, "decisions")
    rows = conn.execute(f"SELECT id, ts, actor, decision, evidence_json FROM decisions WHERE {col} = ? "
                        "AND decision IN (?, ?)", (workstream, *REJECTION_DISMISSAL_DECISIONS)).fetchall()
    return fold({"id": rid, "ts": ts, "actor": actor, "decision": decision, "evidence": decode_evidence(raw)}
                for rid, ts, actor, decision, raw in rows).get(round_key, UNTOUCHED)


def record_transition(operation: str, *, workstream: str, repo_slug: Optional[str], round_key: str, version: str,
                      evidence: Mapping[str, Any], still_current: Callable[[], bool]) -> dict[str, Any]:
    """Append the owner's one ``operation`` (`OPERATIONS`) on round ``round_key`` of ``workstream`` (actor ``human``,
    ``evidence`` plus the round key and the prior transition; stamped after it: `after`) iff, under the `trail.db` write lock, the round's newest
    transition is still ``version`` and allows it (dismiss an undismissed round, undo a dismissed one) and
    ``still_current()`` (re-derived from fresh facts inside that lock) confirms the round is still the governing,
    eligible one serving exactly this operation: else `DismissalConflict` and nothing is written, so a duplicate,
    racing or superseded submission records at most one transition and never touches a replacement. Store failures
    propagate (``sqlite3.Error``, ``OSError``, and whatever ``still_current`` raises)."""
    decision = OPERATIONS[operation]
    if not ROUND_KEY_RE.fullmatch(round_key):
        raise ValueError("round_key must be a served rejection round key")

    prior = None if version == INITIAL_VERSION else version
    full = {**evidence, "round_key": round_key, "operation": operation, "prior_id": prior}
    stamp: dict[str, str] = {}

    def unchanged(conn: sqlite3.Connection) -> None:
        state = _current(conn, workstream, round_key)
        if state.version != version:
            raise DismissalConflict("This rejection changed since it was read: another decision was recorded first.")
        if state.dismissed != (operation == "undo"):
            raise DismissalConflict("This rejection is already in that state.")
        if not still_current():
            raise DismissalConflict("This rejection is no longer the current round, or no longer offers this action.")
        stamp["not_before"] = after(conn, prior) or ""
        return None

    row, _ = log_decision_once(
        decision, existing=unchanged, workstream=workstream, repo_slug=repo_slug, phase="verify", actor="human",
        why="Owner did not accept this rejected round." if operation == "dismiss" else
        "Owner undid the dismissal of this rejected round.", result=RESULTS[decision], evidence=full,
        late=lambda: {"repo_slug": repo_slug, "evidence": full, **stamp})
    return row


def after(conn: sqlite3.Connection, prior: Optional[str]) -> Optional[str]:
    """The earliest ``ts`` of a transition appended after ``prior`` (its round's current transition, read under the
    same write lock): one microsecond after ``prior``'s, so when the clock ties or stepped back the public newest-first
    Trail (``ts DESC, id DESC``) still lists each round's transitions in their causal order; ``None`` without one."""
    found = None if prior is None else conn.execute("SELECT ts FROM decisions WHERE id = ?", (prior,)).fetchone()
    try:
        return None if found is None else iso(parse_iso(str(found[0])) + timedelta(microseconds=1))
    except (ValueError, OverflowError):
        return None
