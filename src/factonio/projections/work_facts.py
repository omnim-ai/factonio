"""What one Workstream snapshot proves about being settled, for the Work index (Pure Core, zero I/O).

`workstreams.project_view` stores `work_facts` beside the detail, so `projections.work` groups a Workstream from typed
evidence (live Cards, confirmed Change states, the plan read) and never from a served label or a missing count.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Optional

from ..foundation.vocabulary import INACTIVE_CARD_STATUSES
from ..metrics.workstream_closure import SETTLED_CHANGE_STATES
from ..metrics.workstream_summary import change_lifecycle
from ..metrics.workstream_summary.core import norm_phase

Card = Mapping[str, Any]

# Any heading that names a Task DAG, at any level: a plan `dependencies.parse_task_dag` rejects is still a plan.
_PLAN_HEADING_RE = re.compile(r"^ {0,3}#{1,6}[ \t].*\btask[ \t]+dag\b", re.IGNORECASE | re.MULTILINE)


def plan_state(plan: Optional[Mapping[str, Any]], planned_units: Optional[int], started: int,
               spec_text: Optional[str], readable: bool) -> str:
    """``unreadable`` (the specification exists but could not be read), ``left`` (a planned Unit has not started),
    ``complete`` (every planned Unit started), ``absent`` (no plan was ever written) or ``unproven`` (a plan exists
    but does not match the started Units, whatever a planned count says)."""
    if not readable:
        return "unreadable"
    if plan is None and spec_text is not None and _PLAN_HEADING_RE.search(spec_text):
        return "unproven"
    unstarted = plan is not None and any(node["unit_key"] is None for node in plan["nodes"])
    if unstarted or (planned_units is not None and planned_units > started):
        return "left"
    return "absent" if plan is None else "complete"


def _is_started(unit: Mapping[str, Any]) -> bool:
    return any(norm_phase(c) == "build" and c.get("status") != "archived" for c in unit["cards"])


def work_facts(units: Sequence[Mapping[str, Any]], cards: Sequence[Card], snapshots: Any, live_checks: bool,
               plan: Optional[Mapping[str, Any]], planned_units: Optional[int], spec_text: Optional[str],
               spec_readable: bool) -> dict[str, Any]:
    """``{live, running, settled, unconfirmed, plan}`` of one Workstream. ``live``: a Card is not finished or a check
    runs; ``settled``: at least one Unit started, and every started Unit and every other Change is confirmed merged or
    closed; ``unconfirmed``: a published Change whose state no forge read confirmed."""
    started = sum(1 for u in units if _is_started(u))
    states = [(u["kind"], change_lifecycle(u, snapshots)) for u in units if _is_started(u) or u["kind"] in ("pr", "local")]
    return {"live": live_checks or any(c.get("status") not in INACTIVE_CARD_STATUSES for c in cards),
            "running": live_checks or any(c.get("status") == "running" for c in cards),
            "settled": started > 0 and all(state in SETTLED_CHANGE_STATES for _, state in states),
            "unconfirmed": any(kind == "pr" and state == "unknown" for kind, state in states),
            "plan": plan_state(plan, planned_units, started, spec_text, spec_readable)}
