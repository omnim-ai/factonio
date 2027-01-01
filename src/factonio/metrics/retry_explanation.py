"""Why each Build and specialist rerun of a Unit did or did not cost a Retry, as public JSON (pure core, zero I/O).

`retry_charges.charge_rows` reads the recorded charges; this renders them with fixed codes, counts and public ids only.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any, Literal, Optional, TypedDict

from ..foundation.validators import validate_decision_id, validate_unit_slug
from ..verification.retry_charges import ChargeRow, RetryRecords, charge_rows

_PUBLIC_CARD_RE = re.compile(r"t_[0-9a-f]{8,16}")


class ExplainedCharge(TypedDict):
    """One `ChargeRow`; an id that is not a public one is withheld, never its charge."""

    state: Literal["charged", "exempt"]
    reason: str
    card_id: Optional[str]
    decision_id: Optional[str]
    run_count: Optional[int]
    check_ids: list[str]


class RetryExplanation(TypedDict):
    """``units``: the rows of each named Unit; ``None`` when unknown."""

    state: Literal["known", "unknown"]
    reason: Optional[Literal["history_unavailable"]]
    units: Optional[dict[str, list[ExplainedCharge]]]


def unknown_explanation() -> RetryExplanation:
    return {"state": "unknown", "reason": "history_unavailable", "units": None}


def _public_card(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and _PUBLIC_CARD_RE.fullmatch(value) else None


def _valid(validate: Callable[[Any], str], value: Any) -> Optional[str]:
    """``value`` when it already is what ``validate`` returns for it, else ``None``."""
    try:
        return value if validate(value) == value else None
    except ValueError:
        return None


def _explained(row: ChargeRow) -> ExplainedCharge:
    receipt = row.decision_id
    if not isinstance(receipt, str) or not re.fullmatch(r"e_[0-9a-f]{12}", receipt):
        receipt = _valid(validate_decision_id, receipt)
    return {"state": "charged" if row.retries else "exempt", "reason": row.reason, "card_id": _public_card(row.card_id),
            "decision_id": receipt, "run_count": row.run_count,
            "check_ids": [cid for cid in row.check_ids if _public_card(cid)]}


def explain_retries(entries: Mapping[Any, Any], runs: Mapping[Any, Any], records: RetryRecords) -> RetryExplanation:
    """Unreadable reruns or a Unit whose name cannot be shown make the whole explanation unknown."""
    if records.reruns is None or any(_valid(validate_unit_slug, unit) is None for unit in entries):
        return unknown_explanation()
    return {"state": "known", "reason": None, "units": {
        unit: [_explained(row) for row in rows] for unit, rows in charge_rows(entries, runs, records).items()}}
