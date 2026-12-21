"""`/v2` Units by stamp (pure, zero I/O): the rows `workstream_projection` decides per Change, folded into one served Unit
per Workstream Unit stamp, so a repair on another Change, on a local branch or without a target yet stays a round of the
Unit it repairs (owner refinement d_705c6b4dc0fc). The Change rows keep deciding every owner action, specialist review,
hold and settlement: a folded Unit serves the Change facts and actions of its Change under review, and the rounds, marks
and status of its whole history.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Optional

from ..metrics.workstream_summary import change_lifecycle, unit_change
from ..metrics.workstream_summary.core import PENDING_STATUSES, chrono_key, norm_phase, unit_slug
from ..metrics.workstream_summary.evidence import attribute, target_claims
from .workstream_actions import build_reason
from .workstream_units import Card, WorkstreamFacts, has_change, planned_rounds

Row = Mapping[str, Any]
Rounds = list[list[Card]]
_STATUS_FIELDS = ("state", "badge", "tone", "is_complete", "panel_ids", "panel_hold", "checks", "countersigned",
                  "countersign_id", "covered_panel_id")


def _stamp(row: Row) -> Optional[str]:
    """The one Unit stamp of a row's Builds, else ``None`` (never folded: without a Build it is no round)."""
    slugs = {unit_slug(c) for c in row["cards"] if norm_phase(c) == "build"}
    return slugs.pop() if len(slugs) == 1 else None


def _repos(row: Row, facts: WorkstreamFacts) -> set[str]:
    """Every repository a row names (its Change's, its Builds' own stamps), by registered slug when it has one."""
    named = {str((unit_change(str(row["key"]), row["cards"]) or ("",))[0]),
             *(str(c.get("repo_stamp") or "") for c in row["cards"] if norm_phase(c) == "build")}
    return {(facts.repo_policies.get(r.strip().lower()) or (None, None, None))[2] or r.strip().lower()
            for r in named if r.strip()}


def _reviewed_at(row: Row) -> Any:
    """Creation order of a Change row's newest card other than a Build still queued or running, else ``None``."""
    return max((chrono_key(c) for c in row["cards"]
                if norm_phase(c) != "build" or c.get("status") not in PENDING_STATUSES), default=None)


def _lead(rows: Sequence[Row]) -> Row:
    """The row whose Change is under review: the newest one with a card beyond a waiting Build, so a repair's own
    Change takes over once its Build stops; else the newest Change, else the first row (``rows`` oldest first)."""
    changes = [r for r in rows if has_change(r)]
    reviewed = [r for r in changes if _reviewed_at(r) is not None]
    return max(reviewed, key=_reviewed_at) if reviewed else (changes or rows[:1])[-1]


def _folds(rows: Sequence[Row], facts: WorkstreamFacts) -> list[list[Row]]:
    """One stamp's rows (oldest first) as served Units: together, except that work started after a merged or closed
    Change without one of its own is served beside it (a settled row never hides live work), and rows that name
    different repositories are never joined."""
    if len(rows) < 2 or len(set().union(*(_repos(r, facts) for r in rows))) > 1:
        return [[r] for r in rows]
    at = next(i for i, r in enumerate(rows) if r is _lead(rows))
    if at + 1 < len(rows) and change_lifecycle(rows[at], facts.meta.get("change_gates")) in ("merged", "closed"):
        return [list(rows[:at + 1]), *_folds(rows[at + 1:], facts)]
    return [list(rows)]


def _actions(lead: Row, newest: Card, facts: WorkstreamFacts) -> list[Mapping[str, Any]]:
    """The lead's actions; its review countersign waits for the Unit's ``newest`` card when that is a queued or running
    Build naming no Repository (one that names it already decided this: `workstream_actions.Retirements`)."""
    if norm_phase(newest) != "build" or newest.get("status") not in PENDING_STATUSES or newest.get("repo_stamp"):
        return list(lead["actions"])
    return [{**a, "enabled": False, "disabled_reason": build_reason(newest, facts)}
            if a["enabled"] and a["kind"] == "countersign" else a for a in lead["actions"]]


def _joined(rows: Sequence[Row], facts: WorkstreamFacts) -> Row:
    """One served row of a stamp's Change rows: the lead's Change, review and actions, the first row's title
    and the newest row's status."""
    lead = _lead(rows)
    cards = sorted((c for r in rows for c in r["cards"]), key=chrono_key)
    newest = next(r for r in rows if any(c is cards[-1] for c in r["cards"]))
    return {**lead, **{k: newest[k] for k in _STATUS_FIELDS}, "title": rows[0]["title"], "cards": cards,
            "change_row": lead, "actions": _actions(lead, cards[-1], facts)}


def fold_units(rows: Sequence[Row], rounds: Sequence[Rounds], facts: WorkstreamFacts) -> tuple[list[Row], list[Rounds]]:
    """``(served rows, their rounds)`` of the Workstream's Change ``rows`` (newest first) and their ``rounds``: a row
    alone on its stamp unchanged, else `_joined` with every round planned on its own Change and its receipts attributed
    once (`evidence.attribute`), at its newest row's place."""
    by_stamp: dict[str, list[Row]] = {}
    for row in reversed(rows):
        if (slug := _stamp(row)) is not None:
            by_stamp.setdefault(slug, []).append(row)
    joined = {id(fold[-1]): fold for mine in by_stamp.values() for fold in _folds(mine, facts) if len(fold) > 1}
    if not joined:
        return list(rows), list(rounds)
    dropped = {id(r) for fold in joined.values() for r in fold[:-1]}
    served = [_joined(joined[id(r)], facts) if id(r) in joined else r for r in rows if id(r) not in dropped]
    plans = {str(u["key"]): planned_rounds(u, facts.evidence.run_heads) for u in served}
    claims, own_rounds = target_claims(plans), {id(r): x for r, x in zip(rows, rounds, strict=True)}
    out: list[Row] = []
    for unit in served:
        plan = plans[str(unit["key"])]
        out.append({**unit, "round_plan": plan, "round_receipts": attribute(
            plan, facts.evidence.receipts, claims, str(unit["key"]))} if "change_row" in unit else unit)
    return out, [[list(r.cards) for r in plans[str(u["key"])]] if "change_row" in u else own_rounds[id(u)] for u in out]
