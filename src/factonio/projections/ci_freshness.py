"""CI snapshot freshness of the `/v2` Workstream reads: each Unit's optional ``ci_freshness``.

Pure core. `unit_facts` folds one Unit's stored Merge Gate snapshot, its automatic refresh target and its lifecycle
into clock-free facts that are memoized with the Workstream view; `at` and `apply` add the clock at the read boundary,
so a warm (memoized or restored) view still expires the moment its deadline passes, with no store change. Age and
next eligibility come from the refresher's own policy (`trail.gate_snapshot_ttl_s`, the TTL
`repos.kick_gate_refresh_if_due` applies to the same target and head); HEAD and Build validity (``outdated``) stay
separate from age. Display only: it never feeds a gate verdict, landing or a refresh, and a GET never queries the forge.
"""

from __future__ import annotations

import time
from collections.abc import Collection, Mapping
from typing import Any, Optional, Sequence

from ..foundation.vocabulary import on_fork
from ..metrics.workstream_summary import change_lifecycle, unit_gate_snapshot
from ..trail.gate_snapshots import gate_snapshot_ttl_s
from ..trail.live_progress import canonical_repo_key
from .served import served_text
from .workstream_actions import refresh_target
from .workstream_units import WorkstreamFacts, epoch_ms, lifecycle_unit

FRESHNESS_STATES: tuple[str, ...] = ("fresh", "expired", "unavailable", "outdated", "missing")
_SETTLED = ("merged", "closed")

Facts = dict[str, Optional[Any]]
Served = dict[str, Optional[Any]]


def unit_facts(unit: Mapping[str, Any], facts: WorkstreamFacts) -> Optional[Facts]:
    """Clock-free freshness facts of one Unit row, else ``None`` when it has no automatic refresh target (local,
    unregistered, merged or closed work). ``state`` is ``missing`` (no usable observation), ``unavailable`` (the newest
    observation is a failed forge read, with or without a HEAD), ``outdated`` (another HEAD or older than the Build)
    or ``fresh`` until ``due_ms``; ``last_ok_ms`` is the last successful observation (never a failed attempt) and
    ``target`` the refresher's own key of the Change (`repos.gate_refresh.GateKey`)."""
    unit = lifecycle_unit(unit, facts)
    snapshots = facts.meta.get("change_gates")
    target = refresh_target(unit, facts)
    if target is None or unit["merged"] or change_lifecycle(unit, snapshots) in _SETTLED:
        return None
    key = [canonical_repo_key(target["repo_slug"]), target["change_id"], str(target.get("target_repo")).lower() if on_fork(target) else None]
    gate = unit_gate_snapshot(unit, snapshots)
    if gate is None:  # due since the Unit started: a stable deadline, so repeated reads serve identical Units
        started = [ms for c in unit["cards"] if (ms := epoch_ms(c.get("created_at"))) is not None]
        return {"state": "missing", "last_ok_ms": None, "checked_ms": None, "due_ms": min(started, default=None), "target": key}
    snap = gate["snapshot"]
    ok = snap.get("ok") is True
    checked = epoch_ms(snap.get("checked_at"))
    last_ok = checked if ok else epoch_ms(snap.get("last_ok_at"))
    state = "unavailable" if not ok else "outdated" if gate["stale"] else "fresh"
    head = target.get("head_sha") if isinstance(target.get("head_sha"), str) else None
    due = None if checked is None else checked + 1000 * gate_snapshot_ttl_s(snap, head)
    return {"state": state, "last_ok_ms": last_ok, "checked_ms": checked, "due_ms": due, "target": key}


def index(units: Sequence[Mapping[str, Any]], facts: WorkstreamFacts) -> dict[str, Facts]:
    """`unit_facts` of every Unit with a refresh target, by its served key (`_unit_detail`'s)."""
    out: dict[str, Facts] = {}
    for unit in units:
        found = unit_facts(unit, facts)
        if found is not None:
            out[served_text(unit["key"], roots=facts.host_roots) or "unit"] = found
    return out


def reading(view: Any, under_way: Collection[tuple[str, int, Optional[str]]]) -> tuple[str, ...]:
    """The served keys of one view's Units whose own Change is among the forge reads ``under_way`` (`repos.gate_reads_under_way`)."""
    return tuple(key for key, f in view[1]["ci_freshness"].items() if tuple(f["target"]) in under_way)


def served(found: Optional[Mapping[str, Any]], now_ms: int) -> Optional[Served]:
    """The public ``{state, last_ok_ms, refresh_at_ms}`` of `unit_facts` at ``now_ms`` (UTC epoch ms): a fresh
    observation is ``expired`` from its deadline on; undated, future-dated or (clock skew) future-anchored evidence is
    due at once (``refresh_at_ms`` == ``now_ms``)."""
    if found is None:
        return None
    due, checked = found["due_ms"], found["checked_ms"]
    if due is None or (checked is not None and checked > now_ms) or (found["state"] == "missing" and due > now_ms):
        due = now_ms
    state = found["state"]
    if state == "fresh" and now_ms >= due:
        state = "expired"
    return {"state": state, "last_ok_ms": found["last_ok_ms"], "refresh_at_ms": due}


def at(view: Any, now_ms: int) -> dict[str, Optional[Served]]:
    """Every Unit's served freshness of one memoized ``(detail, attention facts)`` view at ``now_ms``; an entry the
    view predates (no ``ci_freshness`` facts) serves none."""
    found = view[1].get("ci_freshness") if isinstance(view[1], Mapping) else None
    return {key: served(f, now_ms) for key, f in (found or {}).items()}


def apply(payload: Mapping[str, Any], clocked: Mapping[str, Optional[Served]]) -> dict[str, Any]:
    """A list summary or a detail with each Unit's ``ci_freshness`` (``None`` without a refresh target); never mutates
    the shared memoized ``payload``."""
    return {**payload, "units": [{**u, "ci_freshness": clocked.get(u["key"])} for u in payload["units"]]}


def page_key(clocks: Mapping[str, Mapping[str, Optional[Served]]]) -> tuple[Any, ...]:
    """A hashable digest of every served freshness of one list read (part of its rendered-page memo key)."""
    return tuple(sorted((ws, key, tuple(sorted((s or {}).items()))) for ws, c in clocks.items() for key, s in c.items()))


def now_ms() -> int:
    """The Dashboard's clock (UTC epoch ms) for one read."""
    return int(time.time() * 1000)
