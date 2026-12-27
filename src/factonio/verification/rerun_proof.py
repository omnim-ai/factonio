"""What the recorded Decision Trail rows prove of a rerun's target (Pure Core, zero I/O): its Mechanical Verification
receipt still holds, and no landing or publication took the reviewed head further. The admission asks these of the live rows
(`orchestrator.rerun_target`), an offer of the rows of its read (`repos.rerun_evidence`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Optional

from ..foundation.vocabulary import MECHANICAL_VERIFY_DECISION, landed_as, on_fork
from .formal import validate_mechanical_verify_receipt
from .specialist_rerun import FULL_VERIFY

Row = Mapping[str, Any]


def receipt_problem(did: Optional[str], row: Optional[Row], binding: Row) -> Optional[str]:
    """Why the Decision Trail ``row`` of the round's Mechanical Verification receipt ``did`` no longer proves its exact
    target (``None``: it does)."""
    if did is None or row is None or row["is_superseded"] or row["decision"] != MECHANICAL_VERIFY_DECISION:
        return f"this round's Mechanical Verification receipt is missing or superseded; {FULL_VERIFY}"
    target, receipt = binding["target"], row["evidence"]
    ok, _ = validate_mechanical_verify_receipt(
        receipt, target_mode="local" if "branch" in target else "pr", head_sha=binding["head_sha"],
        base_branch=binding["base_branch"], pr_number=target.get("pr_number"), branch=target.get("branch"))
    return None if ok and receipt.get("unit") == binding["unit"] else \
        f"this round's Mechanical Verification receipt {did} is no longer valid; {FULL_VERIFY}"


def landing_problem(landings: Iterable[Row], ids: Sequence[Any], head: str) -> Optional[str]:
    """Why an active ``land_change`` row makes the review of ``head`` read-only: a landing of one of ``ids`` (the Change or
    branch) merged it, or handed it to its forge's merge queue, and that write is out of our hands."""
    for row in landings:
        change, landed = landed_as(row["evidence"])
        if row["result"] in ("merged", "queued") and str(landed or "").lower() == head \
                and any(type(change) is type(i) and change == i for i in ids):
            return f"this head is already {'landed' if row['result'] == 'merged' else 'queued to merge'} ({row['id']}); " \
                   "its review is read-only"
    return None


def published_as(publications: Iterable[Row], branch: str, head: str) -> list[Any]:
    """The Changes the ``publish_change`` rows say ``branch`` became at exactly the reviewed ``head``; one on the
    integration fork has a number of that fork."""
    return [r["evidence"].get("change_id") for r in publications if r["result"] == "published" and not on_fork(r["evidence"])
            and r["evidence"].get("branch") == branch and str(r["evidence"].get("head_sha") or "").lower() == head]


def published_problem(branch: str, change_id: Any) -> str:
    return f"branch {branch} was published as Change #{change_id}; request the rerun through that Change"
