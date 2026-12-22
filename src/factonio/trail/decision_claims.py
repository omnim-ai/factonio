"""Storage-level uniqueness of the Decision Request ledger (schema v6): partial unique indexes over its own rows.

One owner choice per request, proposal and reviewed version; one use of a host confirmation; one intent and one
result per receipt step. They bind whatever row id or retry key a writer uses. History is never rewritten: on a store
whose rows already break a rule the index cannot exist, so the ledger alone refuses writes (`decision_claims_enforced`) while the rest
of the Trail keeps working.
"""

from __future__ import annotations

import sqlite3

_OWNER = "phase = 'decision_request' AND actor IN ('cli', 'human') AND decision = 'decision_request_choice'"
_SYSTEM = "phase = 'decision_request' AND actor = 'factonio' AND decision = 'decision_request_effect'"


def _field(name: str) -> str:
    return f"CASE WHEN json_valid(evidence_json) THEN json_extract(evidence_json, '$.{name}') END"


def _unique(name: str, fields: tuple[str, ...], where: str) -> str:
    return f"CREATE UNIQUE INDEX IF NOT EXISTS {name} ON decisions({', '.join(map(_field, fields))}) WHERE {where}"


CLAIM_INDEXES: dict[str, str] = {
    "uq_decision_request_choice": _unique("uq_decision_request_choice", ("request_id", "proposal_id", "version"), _OWNER),
    "uq_decision_request_proof": _unique("uq_decision_request_proof", ("proof",), _OWNER),
    "uq_decision_request_step": _unique("uq_decision_request_step", ("receipt_id", "step", "phase"),
                                        f"{_SYSTEM} AND {_field('phase')} IN ('intent', 'result')"),
}


def create_decision_claims(conn: sqlite3.Connection) -> None:
    """Create every index the stored rows allow (inside the caller's migration transaction)."""
    for statement in CLAIM_INDEXES.values():
        try:
            conn.execute(statement)
        except sqlite3.IntegrityError:
            continue  # existing duplicates: left absent, so `decision_claims_enforced` refuses the ledger's writes


def decision_claims_enforced(conn: sqlite3.Connection) -> bool:
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'decisions'")}
    return CLAIM_INDEXES.keys() <= names
