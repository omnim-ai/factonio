"""Everything the Verify rules read about one target, already loaded (Pure Core, zero I/O).

`orchestrator.preview_evidence` reads both stores once, in one snapshot each, and `repos.verify_index` takes from that what
each of any number of targets depends on. The rules are those a single Publish or landing asks (`panel.local_branch_verification_status`, `repos.publish_verify`):
given ``facts`` they take their Cards and rounds from here instead of opening the stores.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Optional

Row = dict[str, Any]
RunsByTask = dict[str, list[dict[str, Any]]]


@dataclass(frozen=True)
class VerifyFacts:
    """``runs``: those of every worker Card of the ``workstream``. A local revision needs ``local``, the Cards on the
    board that verify it, by branch, and ``rounds``, the Verify rounds that name them, newest first (superseded ones
    too). A Change needs the rest: ``merge_only``, its merge-only Build records (``None``: unreadable), ``cards``, every
    Build of the Units these name, archived too, in creation order, ``checks``, its Verify Cards with their runs, and
    ``updates``, its recorded base updates that may lead on from a head. ``merged`` keeps the heads each merge-only
    Build admits once they were worked out, also for a copy of these facts."""

    workstream: str
    cards: Sequence[Row] = ()
    runs: RunsByTask = field(default_factory=dict)
    local: Mapping[str, list[Row]] = field(default_factory=dict)
    rounds: Sequence[Row] = ()
    merge_only: Optional[Sequence[Row]] = ()
    checks: Sequence[tuple[Row, list[Row]]] = ()
    updates: Callable[[str], Sequence[Row]] = lambda head_sha: ()
    merged: dict[str, frozenset[str]] = field(default_factory=dict)

    def require(self, workstream: Optional[str]) -> None:
        """``ValueError`` for another Workstream: its Cards were not read, which must not look like none."""
        if workstream != self.workstream:
            raise ValueError("these Verify facts were read for another Workstream")

    def local_cards(self, branch: str, workstream: Optional[str]) -> tuple[str, list[Row], RunsByTask]:
        """What `store_kanban.query_local_verify_cards` answers for ``branch``."""
        self.require(workstream)
        return "ok", list(self.local.get(branch, ())), self.runs

    def panel_cards(self, assignee: str) -> tuple[list[Row], RunsByTask]:
        """What `store_kanban.query_panel_tasks` answers, before its Panel filter."""
        mine = [(t, runs) for t, runs in self.checks if t.get("assignee") == assignee]
        return [t for t, _ in mine], {str(t["id"]): runs for t, runs in mine}

    def spawned(self, workstream: Optional[str], *, include_superseded: Optional[bool] = None) -> list[Row]:
        """What `trail.query_decisions_by_name` answers for the Workstream's ``spawn_verify`` rows."""
        self.require(workstream)
        return [r for r in self.rounds if include_superseded is not False or not r["is_superseded"]]
