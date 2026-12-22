"""The one read behind every statistic's Retry count: `verification.panel.summarize_unit_retries` over whole Workstreams.

A metric window, a page or a filter selects which Builds are reported, never which evidence decides their charges: a
check, a specialist or an archived Build outside the selection still does.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Collection, Mapping, Optional, Sequence

from ..foundation.store_kanban import query_workstreams_cards
from ..trail import VerifyRows
from ..verification.panel import retry_count_unknown, summarize_unit_retries

UnitEntries = Mapping[str, Mapping[str, Any]]  # Card id -> its Unit's entry (`summarize_unit_retries` ``entry_of_card``)


def unit_entries(conn: sqlite3.Connection, workstreams: Collection[str], verify_rows: VerifyRows, *, assignee: str) -> UnitEntries:
    """The Retry count of every Unit (the implicit ones too) of ``workstreams``, from all their Cards in the caller's
    `kanban.db` read and ``verify_rows`` (`trail.verify_rows_from_trail` of them; a missing key is unknown). A board that
    cannot be read raises ``sqlite3.Error``."""
    status, cards, runs = query_workstreams_cards(Path(), workstreams=sorted(workstreams), assignee=assignee, conn=conn)
    if status != "ok":
        raise sqlite3.DatabaseError(f"kanban.db is {status}")
    entries: UnitEntries = summarize_unit_retries([c for mine in cards.values() for c in mine], runs, implicit_unit=True,
                                                  verify_rows=verify_rows)["entry_of_card"]
    return entries


def unit_executions(builds: Sequence[Mapping[str, Any]], runs_by_task: Mapping[str, Any],
                    entries: Optional[UnitEntries]) -> tuple[list[int], bool]:
    """``(budgeted executions per executed Unit of ``builds``, is some Unit's count unknown)``. A stamped Unit is one
    member, an unstamped Build Card its own; each is one execution plus its own ``builds`` it was charged for. A member
    that neither ran, repeats nor was charged is not executed; an unknown one is left out, never averaged as zero.
    ``entries`` ``None``: the evidence could not be read."""
    members: dict[str, tuple[Mapping[str, Any], list[str]]] = {}
    executions, unknown = [], entries is None
    for build in builds:
        cid, ran = str(build["id"]), bool(runs_by_task.get(build["id"]))
        entry = (entries or {}).get(cid)
        if entry is not None and cid not in entry["card_ids"]:
            continue  # cancelled before it ran: it dates and repeats nothing
        if entry is not None:
            key = cid if entry["unit"] is None else str(entry["card_ids"][0])
            members.setdefault(key, (entry, []))[1].append(cid)
        elif not build.get("workstream") and ran:  # no Workstream, so no Unit another Build could repeat
            executions.append(1)
    for entry, own in members.values():
        if retry_count_unknown(entry):
            unknown = True
            continue
        charged = len(set(entry["charged_ids"]) & set(own))
        if len(own) > 1 or charged or runs_by_task.get(own[0]):
            executions.append(1 + charged)
    return executions, unknown
