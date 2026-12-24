"""The checks every forge write runs first: publish, land and restack refuse while their Workstream is paused (#476),
refuse ``state_unknown`` while its state cannot be established, and refuse ``integration_unavailable`` for a
Workstream bound to an integration branch (#741), whose deliveries must never reach these direct paths.

The Workstream is the caller's explicit one, else every Workstream whose Build Card recorded the target (its branch
or Change) and, for a Change number, every Workstream a ``publish_change`` Trail row that created that Change names or
whose Build Card recorded that row's branch (a local-first Build records only its branch). Each is checked through
the creation gate's own state read (`store_kanban.forge_gate_refusal`). Reads only: nothing here records, holds or
creates anything.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import Any, Mapping, Optional

from ..config.config import get_repo
from ..foundation.store_kanban import CardStateUnknown, forge_gate_refusal, task_workstream
from ..foundation.validators import validate_branch_field
from ..foundation.vocabulary import StateUnknown
from ..trail.audit import ACTIVE_DV_SQL, evidence_object
from ..trail.store import (
    query_trail_ro, read_trail_snapshot, resolve_db_path, row_to_dict, trail_db_exists, trail_health, workstream_column,
)
from ..verification.delivery_target import UNBOUND, DeliveryBinding
from .build_records import board_builds, recorded_target


def _records(task: Mapping[str, Any], runs: list[dict[str, Any]], repo: Optional[str], change: Any) -> bool:
    """Whether a Build Card recorded ``change`` (a branch name, or a Change number) of ``repo``: in its trusted stamp
    or handoff, or as its worktree branch. A Build that recorded no repository matches any, and one whose recorded
    target cannot be parsed matches too (its Workstream is then checked: fail closed)."""
    try:
        handoff, pr, target = recorded_target(task, runs)
    except (TypeError, ValueError):
        return True
    recorded = {str(r).lower() for r in (target["repo"], handoff.get("repo"), (pr or {}).get("repo")) if r}
    if repo is not None and recorded and repo.lower() not in recorded:
        return False
    if isinstance(change, str):
        return change in {target["branch"], handoff.get("branch"), task.get("branch_name")}
    return change in {target["pr_number"], (pr or {}).get("number"), handoff.get("pr_number")}


def _publish_rows(repo: str) -> list[dict[str, Any]]:
    """Every active ``publish_change`` row of ``repo`` (any spelling its rows carry); `CardStateUnknown` when
    `trail.db` is missing or unhealthy (`trail_health`: a row there may link the Change). Never creates it."""
    entry = get_repo(repo)
    spellings = sorted({str((entry or {}).get("slug") or ""), repo, repo.lower()} - {""})
    path = resolve_db_path(None)
    problem = trail_health(path, write_probe=False)
    if problem is not None:
        raise CardStateUnknown(f"the Decision Trail {path.name} is {problem}")
    sql = ACTIVE_DV_SQL.format(decisions="?", where=f"AND d.repo_slug IN ({', '.join('?' * len(spellings))})")
    with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
        return [row_to_dict(r) for r in conn.execute(sql, ["publish_change", *spellings])]


def _published(repo: Optional[str], change: Any) -> tuple[set[str], set[str]]:
    """``(Workstreams, branches)`` named by every active ``publish_change`` row of ``repo`` that created Change number
    ``change``; `CardStateUnknown` when the Repository registry or `trail.db` cannot be read (a row there may link it).
    """
    if isinstance(change, bool) or not isinstance(change, int) or not repo:
        return set(), set()
    try:
        rows = _publish_rows(repo)
    except (sqlite3.Error, OSError, ValueError) as exc:
        raise CardStateUnknown(f"the Decision Trail publish records are unreadable ({exc})") from None
    links = [r["evidence"] | {"workstream": r["workstream"]} for r in rows
             if isinstance(r["evidence"], dict) and r["evidence"].get("change_id") == change
             and r["evidence"].get("target") != "integration"]  # a fork numbers its own Changes
    return ({str(e["workstream"]) for e in links if e["workstream"]},
            {e["branch"] for e in links if isinstance(e.get("branch"), str)})


def recording_workstreams(repo: Optional[str], change: Any) -> list[str]:
    """Every Workstream whose Build Card (any status) recorded ``change`` of ``repo``, or, for a Change number, that
    a ``publish_change`` row creating it names or whose Build recorded that row's branch (`_published`), sorted;
    `CardStateUnknown` when the board or the Trail is missing, unreadable or corrupt (a record there may name it)."""
    named, branches = _published(repo, change)
    try:
        builds, runs = board_builds()
    except (sqlite3.Error, OSError) as exc:
        raise CardStateUnknown(f"the board kanban.db is unreadable ({exc})") from None
    targets = [change, *sorted(branches)]
    return sorted(named | {task_workstream(b) for b in builds
                           if any(_records(b, list(runs.get(b["id"]) or []), repo, t) for t in targets)})


# The ``start_workstream`` evidence key recording a binding. The newest row that carries it governs, in append order: a
# later row without the key never unbinds, ``null`` does. No released command writes it yet (#741), so every Workstream
# reads as unbound until binding ships.
BINDING_KEY = "integration_branch"


def _start_rows(workstream: str) -> list[dict[str, Any]]:
    """Every ``start_workstream`` row of ``workstream`` in append order; ``ValueError`` when the stored evidence of one
    is not a JSON object, which the public row shape would show as evidence without a binding."""
    path = resolve_db_path(None)
    if not trail_db_exists(path):
        return []
    with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
        stored = conn.execute(f"SELECT * FROM decisions WHERE {workstream_column(conn, 'decisions')} = ? "
                              "AND decision = 'start_workstream' ORDER BY rowid", (workstream,)).fetchall()
        if any(evidence_object(row["evidence_json"]) is None for row in stored):
            raise ValueError("a start record is unreadable")
        return [row_to_dict(row) for row in stored]


def _row_binding(workstream: str, row: Mapping[str, Any]) -> DeliveryBinding:
    branch = row["evidence"][BINDING_KEY]
    if branch is None:
        return DeliveryBinding("unbound", workstream)
    try:
        clean = validate_branch_field(branch, BINDING_KEY)
    except ValueError:
        return DeliveryBinding("unknown", workstream, reason="its recorded integration branch is not a branch name")
    return DeliveryBinding("bound", workstream, clean, str(row["id"]), str(row["repo_slug"] or ""))


def workstream_binding(workstream: str) -> DeliveryBinding:
    """The recorded binding of ``workstream``; ``unknown`` when its board or Trail state cannot be established."""
    try:
        forge_gate_refusal(workstream, "delivering")  # raises on a lost or unproven history; a pause is refused later
        rows = _start_rows(workstream)
    except (StateUnknown, sqlite3.Error, OSError, ValueError) as exc:
        return DeliveryBinding("unknown", workstream, reason=str(exc))
    governing = [r for r in rows if BINDING_KEY in r["evidence"]]
    return _row_binding(workstream, governing[-1]) if governing else DeliveryBinding("unbound", workstream)


def governing_binding(named: Optional[str], repo: Optional[str], change: Any) -> DeliveryBinding:
    """The integration binding governing ``change`` of ``repo``: the ``named`` Workstream's when it is bound, else that
    of any Workstream recorded for the Change, so naming another Workstream (or none) never hides a binding. ``unknown``
    wins over ``unbound``. A missing ``change`` checks only ``named``."""
    names = [named] if named else []
    try:
        names += [n for n in (recording_workstreams(repo, change) if change else []) if n != named]
    except StateUnknown as exc:
        return DeliveryBinding("unknown", exc.workstream or named, reason=str(exc))
    found = [workstream_binding(name) for name in names]
    return next((b for state in ("bound", "unknown") for b in found if b.state == state), UNBOUND)


def _binding_refusal(named: Optional[str], repo: Optional[str], change: Any, action: str) -> Optional[dict[str, Any]]:
    bind = governing_binding(named, repo, change)
    if bind.state == "unbound":
        return None
    if bind.state == "unknown":
        return {"workstream": bind.workstream, "blocked_by": "state_unknown",
                "error": f"state_unknown: the integration branch cannot be established ({bind.reason})"}
    return {"workstream": bind.workstream, "blocked_by": "integration_unavailable",
            "error": f"Workstream {bind.workstream!r} delivers through integration branch {bind.branch!r}: {action} it "
                     "is not available yet, and it never falls back to direct delivery"}


def forge_pause_refusal(workstream: Optional[str], repo: Optional[str], change: Any, action: str
                        ) -> Optional[dict[str, Any]]:
    """``{workstream, error}`` when ``action`` on ``change`` of ``repo`` is refused because its Workstream is paused,
    plus ``blocked_by`` when its state cannot be established (``state_unknown``) or it is bound to an integration
    branch (``integration_unavailable``); else ``None``."""
    named = workstream.strip() if isinstance(workstream, str) and workstream.strip() else None
    try:
        for name in [named] if named else recording_workstreams(repo, change):
            refusal = forge_gate_refusal(name, action)
            if refusal is not None:
                return {"workstream": name, "error": refusal}
    except StateUnknown as exc:
        return {"workstream": exc.workstream or named, "error": str(exc), "blocked_by": exc.blocked_by}
    return _binding_refusal(named, repo, change, action)
