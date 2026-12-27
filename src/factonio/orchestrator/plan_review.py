"""Plan review (Domain Operations): the current plan of one Workstream, read only.

`current_plan` resolves the registered Repository and the Workstream on the board its Trail records, reads the Cards,
and the origin rows and hands them to `projections.plan_source`, which reads the two public documents for the `/v2` read
model too. Everything is read twice and must agree, so a Define that starts or a file that changes
meanwhile never yields a mixed plan. It creates no directory, store or sidecar and writes nothing. Every `PlanRefused`
message is a fixed public sentence: no path, input or store error text.
"""

from __future__ import annotations

import os
import sqlite3
from typing import Any

from ..config.config import plan_approval_lock
from ..foundation.shared_reads import guarded_ro
from ..foundation.store_kanban import open_kanban_ro, query_workstream_cards, read_snapshot, resolve_kanban_db_path
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import StateUnknown
from ..projections.plan_source import PLAN_ROWS, StoreFacts, observe_plan, origin_slugs, recorded_board
from ..repos.plan_policy import registered_repository
from ..trail import read_workstream_rows
from ..verification.plan_review import Plan, PlanNotFound, PlanUnavailable, Target
from .common import facade

_UNKNOWN = "That Repository has no such Workstream."
_UNREADABLE = "The board, the Decision Trail or the Workstream's files could not be read; the plan's state is unknown."


def _read_stores(workstream: str) -> StoreFacts:
    """The Workstream's origin rows, and its Cards on the board its Trail records."""
    found = read_workstream_rows(workstream, PLAN_ROWS)
    path = recorded_board(found) or resolve_kanban_db_path(None)
    with guarded_ro(path, lambda p, immutable: open_kanban_ro(p, strict=True, immutable=immutable)) as conn, \
            read_snapshot(conn):
        if conn is None:
            raise sqlite3.OperationalError("the board is missing")
        status, cards, runs = query_workstream_cards(path, workstream=workstream, conn=conn)
        if status != "ok":
            raise sqlite3.OperationalError("the board is unreadable")
    return StoreFacts(os.path.realpath(path), found, cards, runs)


def _registered(repo_spec: str, workstream: str) -> dict[str, Any]:
    repo = registered_repository(repo_spec, facade().get_repo)
    try:
        validate_workstream_slug(workstream)
    except ValueError:
        raise PlanNotFound(_UNKNOWN) from None
    return repo


def plan_target(repo_spec: str, workstream: str) -> Target:
    """Which board's locks guard the Workstream's plan. It routes and authorizes nothing: the caller compares it with the
    live target under those locks. Owner choices and admissions wait while it reads, so none tears the read."""
    repo = _registered(repo_spec, workstream)
    try:
        with plan_approval_lock(exclusive=True):
            rows = read_workstream_rows(workstream, PLAN_ROWS)
        board = recorded_board(rows) or resolve_kanban_db_path(None)
        if not board.is_file():  # its lock would create the directory
            raise FileNotFoundError("the board is missing")
    except (StateUnknown, sqlite3.Error, OSError, ValueError):
        raise PlanUnavailable(_UNREADABLE) from None
    if origin_slugs(rows) - {repo["slug"]}:
        raise PlanNotFound(_UNKNOWN)
    return Target(os.path.realpath(board), str(repo["repo"]), workstream)


def current_plan(repo_spec: str, workstream: str) -> Plan:
    """The Workstream's current plan; `PlanRefused` for an unknown target or a store that cannot be read."""
    repo = _registered(repo_spec, workstream)
    try:
        plan = observe_plan(repo, workstream, _read_stores(workstream))
        stable = observe_plan(repo, workstream, _read_stores(workstream)) == plan
    except (StateUnknown, sqlite3.Error, OSError, ValueError):  # a malformed Arena manifest is a ValueError
        raise PlanUnavailable(_UNREADABLE) from None
    if not stable:
        raise PlanUnavailable("The plan changed while it was read; run the command again.")
    return plan
