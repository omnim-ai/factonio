"""What one Workstream snapshot proves about being settled, for the Work index (Pure Core, zero I/O).

`workstreams.project_view` stores `work_facts` beside the detail, so `projections.work` groups a Workstream from typed
evidence (live Cards, confirmed Change states, the plan read) and never from a served label or a missing count.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any, Optional

from ..foundation.vocabulary import INACTIVE_CARD_STATUSES
from ..metrics.workstream_closure import SETTLED_CHANGE_STATES
from ..metrics.workstream_summary import change_lifecycle
from ..metrics.workstream_summary.core import list_or_empty, norm_phase
from .dependencies import names_task_dag, planned_entries
from .workstream_units import WorkstreamFacts, epoch_ms

Card = Mapping[str, Any]


def plan_state(plan: Optional[Mapping[str, Any]], planned_units: Optional[int], started: int,
               spec_text: Optional[str], readable: bool) -> str:
    """``unreadable`` (the specification exists but could not be read), ``left`` (a planned Unit has not started),
    ``complete`` (every planned Unit started), ``absent`` (no plan was ever written) or ``unproven`` (a plan exists
    but does not match the started Units, whatever a planned count says)."""
    if not readable:
        return "unreadable"
    if plan is None and spec_text is not None and names_task_dag(spec_text):
        return "unproven"
    unstarted = plan is not None and any(node["unit_key"] is None for node in plan["nodes"])
    if unstarted or (planned_units is not None and planned_units > started):
        return "left"
    return "absent" if plan is None else "complete"


def _has_undated_move(card: Card, runs: Sequence[Mapping[str, Any]], block: Mapping[str, Any]) -> bool:
    """Whether ``card`` last changed at a time no store records: it returned to the queue after it ran or was blocked,
    or it stopped without a completion, an ended run or a block event."""
    status = card.get("status")
    if status == "running":
        return False
    if status in ("todo", "ready"):
        return bool(runs or card.get("started_at") or card.get("block_kind"))
    ends = (card.get("completed_at"), runs[-1].get("ended_at") if runs else None, (block.get("event") or {}).get("created_ms"))
    return all(epoch_ms(end) is None for end in ends)


def _undated_ms(facts: WorkstreamFacts, merged: Sequence[Optional[int]]) -> Optional[int]:
    """The latest moment something no store dated can have happened in the Workstream: ``0`` when there is no such thing,
    ``None`` when nothing bounds it. A Change settled outside Factonio settled by the forge read that first said so
    (the snapshot kept: a settled Change is not read again)."""
    settled = [epoch_ms(s.get("checked_at")) or 0 for s in list_or_empty(facts.meta.get("change_gates"))
               if s.get("state") in SETTLED_CHANGE_STATES
               and facts.landings.pr_entry(f"pr:{str(s.get('repo')).lower()}#{s.get('change_id')}") is None]
    unbounded = facts.meta.get("governing_trail") is None or None in merged or 0 in settled or any(
        _has_undated_move(c, facts.runs.get(str(c.get("id")), ()), facts.block_reasons.get(str(c.get("id"))) or {})
        for c in facts.cards)
    return None if unbounded else max(settled, default=0)


def last_activity(facts: WorkstreamFacts, summarized: Any) -> tuple[Optional[int], Optional[int]]:
    """``(latest_ms, undated_ms)`` of one Workstream: the newest time its read holds, from the summary's
    ``latest_activity_at`` (``summarized``: its Cards and landings), its Cards' runs, blocks and answers, its receipts and
    its recorded decisions; and `_undated_ms`."""
    meta, retry = facts.meta, facts.retry
    merged = [epoch_ms(m.get("ts")) for m in list_or_empty(meta.get("merged_prs"))]
    rows = [*list_or_empty(meta.get("governing_trail")), *facts.receipts, *list_or_empty(meta.get("mechanical_verifications")),
            *facts.dismissals, *((retry.decisions or ()) if retry is not None else ())]
    blocks = [facts.block_reasons.get(str(c.get("id"))) or {} for c in facts.cards]
    times = [epoch_ms(summarized), *merged, *(epoch_ms(row.get("ts")) for row in rows),
             *(epoch_ms(run.get(key)) for runs in facts.runs.values() for run in runs for key in ("started_at", "ended_at")),
             *((b.get("event") or {}).get("created_ms") for b in blocks), *(r.get("ts_ms") for b in blocks for r in b.get("rows") or ())]
    return max((t for t in times if t is not None), default=None), _undated_ms(facts, merged)


def search_text(detail: Mapping[str, Any], work: Mapping[str, Any], public: Callable[[str], str]) -> dict[str, Any]:
    """What a search of the Work tab finds one Workstream by: ``texts`` (its title, slug, Unit titles and planned titles,
    casefolded, each as ``public`` serves it, so no search tells what a response hides) and ``numbers`` (its Changes').
    ``unread``: its plan or its name could not be read, so these may lack one. ``work``: its `work_facts`."""
    units = detail["units"]
    titles = [detail["title"], detail["workstream"], *(u["title"] for u in units), *(p["title"] for p in work["planned"])]
    ids = [(u["change"] or {}).get("change_id") for u in units]
    return {"texts": tuple(public(t).casefold() for t in titles), "numbers": tuple(str(n) for n in ids if type(n) is int),
            "unread": work["plan"] == "unreadable" or not work["name_readable"]}


def _is_started(unit: Mapping[str, Any]) -> bool:
    return any(norm_phase(c) == "build" and c.get("status") != "archived" for c in unit["cards"])


def work_facts(units: Sequence[Mapping[str, Any]], cards: Sequence[Card], snapshots: Any, live_checks: bool,
               plan: Optional[Mapping[str, Any]], planned_units: Optional[int], spec_text: Optional[str],
               spec_readable: bool) -> dict[str, Any]:
    """``{live, running, settled, unconfirmed, plan, planned}`` of one Workstream. ``live``: a Card is not finished or a check
    runs; ``settled``: at least one Unit started, and every started Unit and every other Change is confirmed merged or
    closed; ``unconfirmed``: a published Change whose state no forge read confirmed; ``planned``: `planned_entries`."""
    started = sum(1 for u in units if _is_started(u))
    states = [(u["kind"], change_lifecycle(u, snapshots)) for u in units if _is_started(u) or u["kind"] in ("pr", "local")]
    return {"live": live_checks or any(c.get("status") not in INACTIVE_CARD_STATUSES for c in cards),
            "running": live_checks or any(c.get("status") == "running" for c in cards),
            "settled": started > 0 and all(state in SETTLED_CHANGE_STATES for _, state in states),
            "unconfirmed": any(kind == "pr" and state == "unknown" for kind, state in states),
            "plan": plan_state(plan, planned_units, started, spec_text, spec_readable),
            "planned": planned_entries(plan, spec_text)}


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode("ascii")).hexdigest()


def cards_digest(cards: Sequence[Card]) -> str:
    """The Cards one read of a Workstream found, so two reads can be compared whatever revision either was cached under."""
    return _digest(sorted([str(c.get("id")), *(c.get(k) for k in ("status", "title", "created_at", "completed_at"))] for c in cards))


def reviewed_digest(facts: WorkstreamFacts, units: Sequence[Mapping[str, Any]], closed: bool) -> str:
    """A digest of what the owner's review of a finished Workstream rests on beside its row: its own store revision
    (``version``: its last Card event and Decision Trail row), its Cards and their runs, each Unit's Change and settlement,
    and its plan as written. Nothing of another Workstream, a Repository setting or the time of a read is in it."""
    runs = [[card, [[r.get(k) for k in ("id", "outcome", "ended_at", "head_sha", "verdict")] for r in own]] for card, own in facts.runs.items()]
    changes = [[u["key"], change_lifecycle(u, facts.meta.get("change_gates")), sorted(str(c.get("id")) for c in u["cards"])] for u in units]
    return _digest([facts.version, closed, facts.meta.get("mode"), facts.meta.get("planned_units"), facts.spec_text, facts.spec_readable,
                    cards_digest(facts.cards), sorted(runs, key=lambda r: r[0]), sorted(changes, key=lambda c: c[0])])


def is_finished(closed: bool, facts: Mapping[str, Any], lanes: Collection[str], dated: bool) -> bool:
    """Whether a Workstream that is not paused is finished but not marked Done: no decision or handled item among its inbox
    ``lanes``, nothing live, every started Change settled, and no plan left, unread or unmatched. ``dated``: its last
    activity is known."""
    return (not closed and dated and not {"needs_you", "handled"} & set(lanes) and not facts["live"] and not facts["running"]
            and facts["settled"] and not facts["unconfirmed"] and facts["plan"] in ("absent", "complete"))


def finished_unless_paused(view: tuple[Mapping[str, Any], Mapping[str, Any]], lanes: Collection[str]) -> bool:
    """`is_finished` of one `project_view`, for the reads that serve one Workstream's own state; `workstream_pause.with_pause`
    adds the pause state."""
    detail, facts = view
    return is_finished(facts["closed"] is True, facts["work"], lanes, detail["latest_activity_ms"] is not None)
