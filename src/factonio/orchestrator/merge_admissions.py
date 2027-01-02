"""Merge-only admissions shared by ordinary and merge-only Build requests."""

from __future__ import annotations

import sqlite3
from typing import Any

from ..foundation.store_kanban import CardStateUnknown
from ..ledger import LedgerUnavailable
from ..ledger.merges import merge_history
from ..config.config.settings import digest_matches, private_digest, stable_digest
from ..verification.merge_only import Admission, MergeOnlyRequest, admissions, replayed as _replayed

key_digest = stable_digest


def binding(change: dict[str, Any], req: MergeOnlyRequest) -> str:
    return private_digest(["merge_only", change, req.workstream, req.card_id, req.head_sha, req.base_sha, req.reason])


def replayed(found: list[Admission], req: MergeOnlyRequest, change: dict[str, Any]) -> Admission | None:
    prior = next((a for a in found if digest_matches(a.key_digest, req.idempotency_key)), None)
    return _replayed(found, prior.key_digest, binding(change, req)) if prior else None


Rows = list[dict[str, Any]]


def recorded_rows(workstream: str, *, repo: str | None = None, change_id: int | None = None, key: str | None = None) -> Rows:
    try:
        return merge_history(repo=repo, change_id=change_id, key=key)
    except (LedgerUnavailable, sqlite3.Error, OSError, ValueError) as exc:
        raise CardStateUnknown(f"the merge-only Build records cannot be read ({type(exc).__name__})", workstream) from None


def checked_admissions(rows: Rows, workstream: str) -> list[Admission]:
    try:
        return admissions(rows)
    except ValueError as exc:
        raise CardStateUnknown(str(exc), workstream) from None


def refuse_merge_only_key(idempotency_key: str | None, workstream: str) -> None:
    """An ordinary Build cannot reuse a merge-only delivery key."""
    if isinstance(idempotency_key, str) and idempotency_key and any(
            digest_matches(a.key_digest, idempotency_key) for a in checked_admissions(
                recorded_rows(workstream, key=idempotency_key), workstream)):
        raise ValueError("idempotency_key belongs to a merge-only Build; an ordinary Build needs its own key. "
                         "No Build Card was created.")
