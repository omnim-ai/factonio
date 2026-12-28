# The `/v2/work/*` wire models of `dashboard/schemas.py` (stdlib + Pydantic only, like it): the Work index and a detail's ``work_view``.
#
# Never imported: `dashboard/schemas.py` runs this file in its own namespace after the models these use, so these models
# are that module's own (its ``__module__``, ``__all__`` and OpenAPI). No module docstring: it would replace that
# module's ``__doc__``. The TYPE_CHECKING import is for mypy only.

from typing import TYPE_CHECKING, Any, Final, Literal, Optional

from pydantic import Field, model_validator

if TYPE_CHECKING:
    from dashboard.schemas import InboxLaneV2, UnitDetailV2, WorkstreamStatusV2, _Wire, _non_blank


class ReleaseV2(_Wire):
    """The one combined release of a bound Workstream, never one of its Units: from the fork's integration branch into the
    upstream default branch. Its action is among the Workstream's ``actions``."""

    source_repo: str; source_branch: str; target_repo: str; base_branch: str
    state: Literal["waiting", "verifying", "verified", "published", "merged"]  # waiting: nothing of it is verified yet
    publish_policy: Optional[Literal["ask", "auto"]]; merge_policy: Optional[Literal["ask", "auto"]]  # null: invalid
    hold: Optional[str]  # why it waits, or what happens to it automatically
    review: Optional[UnitDetailV2]  # the checks, gate and review of its newest Card group


class WorkUnitRefV2(_Wire):  # one started Unit of the detail's own ``units``, by key
    key: str = Field(min_length=1); status_label: str = Field(min_length=1); blocked_reason: Optional[str]; item_ids: list[str]


class WorkPlannedV2(_Wire):  # a plan node no Unit started; number: its ``dependency_plan`` node
    number: int = Field(ge=1); slug: str = Field(min_length=1); title: str = Field(min_length=1)


class WorkViewV2(_Wire):
    """What the Work detail lists, in order: Units still open, planned ones, settled ones; ``item_ids``: the inbox items
    of no served Unit. ``uncertain``: what is unknown about the Workstream, in words, as its Work index row says it."""

    open: list[WorkUnitRefV2]; planned: list[WorkPlannedV2]; done: list[WorkUnitRefV2]; item_ids: list[str]; uncertain: Optional[str]


def _check_work_view(view: Optional[WorkViewV2], keys: list[str], plan: Any) -> None:
    if view is None:
        return
    refs = [*view.open, *view.done]
    ids = [*view.item_ids, *(i for r in refs for i in r.item_ids)]
    if sorted(r.key for r in refs) != sorted(keys) or len(set(ids)) != len(ids):
        raise ValueError("work_view lists every served Unit once and every inbox item once")
    if [p.number for p in view.planned] != [n.number for n in (plan.nodes if plan is not None else ()) if n.unit_key is None]:
        raise ValueError("work_view plans exactly the nodes no Unit started, in plan order")


WorkGroupKindV2 = Literal["needs_you", "in_progress", "finished", "idle", "maintenance"]
_WORK_GROUPS: Final = ("needs_you", "in_progress", "finished", "idle", "maintenance")


class WorkItemRefV2(_Wire):  # one `GET /v2/inbox` item of a row; unit_key null: a question to the Workstream itself
    id: str = Field(min_length=1); unit_key: Optional[str]; lane: InboxLaneV2; label: str = Field(min_length=1)


class WorkProgressV2(_Wire):  # settled Units of every known one
    done: int = Field(ge=0); total: int = Field(ge=1)


class WorkRowV2(_Wire):
    """One Workstream, or (``workstream`` null) one inbox item no Workstream owns; ``id`` is its slug, or
    ``item:`` and the item's id (no slug holds a ``:``), so no two rows share one."""

    id: str = Field(min_length=1)
    workstream: Optional[str]
    title: str = Field(min_length=1)
    repo: Optional[str]
    status: Optional[WorkstreamStatusV2]  # the served status, unchanged by the group; null: a loose item
    status_label: str = Field(min_length=1)  # what the row reads: ``Finished`` in that group, ``Paused`` while paused
    summary: str = Field(min_length=1)
    created_ms: Optional[int] = Field(ge=0)
    latest_activity_ms: Optional[int] = Field(ge=0)
    progress: Optional[WorkProgressV2]
    paused: Optional[bool]  # null: unknown, or a loose item
    uncertain: Optional[str]  # what is unknown about an open Workstream, in words
    decision_count: int = Field(ge=0)  # pending questions, never their options
    items: list[WorkItemRefV2]

    @model_validator(mode="after")
    def _row(self) -> "WorkRowV2":
        ids = [i.id for i in self.items]
        if len(set(ids)) != len(ids) or self.decision_count != sum(1 for i in self.items if i.lane == "needs_you"):
            raise ValueError("items are distinct and decision_count is how many of them need the owner")
        if self.id != self.workstream and (self.workstream is not None or [f"item:{i}" for i in ids] != [self.id]):
            raise ValueError("a row is one Workstream or exactly one loose item")
        return self


class WorkGroupV2(_Wire):
    kind: WorkGroupKindV2; count: int; rows: list[WorkRowV2]


class WorkOutsideV2(_Wire):  # pending decisions a Repository filter cannot place; never part of the filtered totals
    count: int; decision_count: int; rows: list[WorkRowV2]


class WorkActiveResponse(_Wire):
    """`GET /v2/work/active`: every group whole (never clipped), each row once."""

    groups: list[WorkGroupV2]
    active_count: int  # rows of the first two groups
    all_count: int = Field(ge=0)  # matching Workstreams, history included; loose items excluded
    decision_count: int  # pending questions in ``needs_you``
    outside: WorkOutsideV2
    partial: bool  # a pause state or a plan could not be read

    @model_validator(mode="after")
    def _counts(self) -> "WorkActiveResponse":
        sections: list[WorkGroupV2 | WorkOutsideV2] = [*self.groups, self.outside]
        ids = [r.id for s in sections for r in s.rows]
        if tuple(g.kind for g in self.groups) != _WORK_GROUPS or len(set(ids)) != len(ids):
            raise ValueError("groups are the five kinds in order and no row appears twice")
        if any(s.count != len(s.rows) for s in sections) or self.active_count != sum(g.count for g in self.groups[:2]):
            raise ValueError("every count covers its whole group")
        pending = [sum(r.decision_count for r in s.rows) for s in sections]
        if pending != [self.decision_count, 0, 0, 0, 0, self.outside.decision_count]:
            raise ValueError("every pending question is counted, in needs_you or outside")
        return self


class WorkWeekV2(_Wire):  # start: the Monday (ISO date) its rows were created from; null: creation time unknown
    start: Optional[str] = Field(pattern=r"^\d{4}-\d{2}-\d{2}$"); count: int = Field(ge=1); rows: list[WorkRowV2] = Field(min_length=1)


class WorkAllResponse(_Wire):
    """`GET /v2/work/all`: one page of the history, newest first. A week cut by the page keeps its whole ``count``."""

    weeks: list[WorkWeekV2]
    total_count: int = Field(ge=0)  # every matching Workstream
    has_more: bool
    next_cursor: Optional[str]  # for ``before``, with the same filters; null on the last page
    partial: bool  # the pause state or the plan of a matching open Workstream could not be read

    @model_validator(mode="after")
    def _page(self) -> "WorkAllResponse":
        ids = [r.workstream for w in self.weeks for r in w.rows]
        if None in ids or len(set(ids)) != len(ids) or len({w.start for w in self.weeks}) != len(self.weeks):
            raise ValueError("every row is one Workstream and every week appears once")
        if any(w.count < len(w.rows) for w in self.weeks) or sum(w.count for w in self.weeks) > self.total_count:
            raise ValueError("counts cover the whole result")
        if self.has_more != (self.next_cursor is not None):
            raise ValueError("next_cursor is served exactly while there is more")
        return self


class WorkDoneEntryV2(_Wire):  # one finished Workstream as reviewed; pin: a digest of the state it was in
    workstream: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
    title: str = Field(min_length=1)
    repo: Optional[str]
    pin: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _clean(self) -> "WorkDoneEntryV2":
        _non_blank(self.title, "title")
        if self.repo is not None:
            _non_blank(self.repo, "repo")
        return self


def _check_named_once(rows: "list[WorkDoneEntryV2] | list[WorkDoneResultV2]") -> None:
    if len({r.workstream for r in rows}) != len(rows):
        raise ValueError("every Workstream is listed once")


class WorkDoneReviewResponse(_Wire):
    """`GET /v2/work/done-review`: the whole Finished group. ``review`` confirms exactly these ``entries``; without one,
    ``disabled_reason`` says why nothing can be confirmed."""

    entries: list[WorkDoneEntryV2]
    count: int
    review: Optional[str]
    disabled_reason: Optional[str]

    @model_validator(mode="after")
    def _whole(self) -> "WorkDoneReviewResponse":
        _check_named_once(self.entries)
        if self.count != len(self.entries) or (self.review is None) == (self.disabled_reason is None):
            raise ValueError("count covers every entry, and either review or disabled_reason is served")
        if self.review is not None and not self.entries:
            raise ValueError("an empty review confirms nothing")
        return self


class WorkDoneRequest(_Wire):  # the served review and its entries, unchanged
    review: str = Field(min_length=1, max_length=400)
    entries: list[WorkDoneEntryV2] = Field(min_length=1)
    confirmed: Literal[True]

    @model_validator(mode="after")
    def _distinct(self) -> "WorkDoneRequest":
        _check_named_once(self.entries)
        return self


class WorkDoneResultV2(_Wire):  # reason: why it is not confirmed Done; decision_id: the Done decision in force, where there is one
    workstream: str
    title: str = Field(min_length=1)
    outcome: Literal["done", "already_done", "changed", "refused", "not_found", "unreadable"]
    reason: Optional[str]
    decision_id: Optional[str]

    @model_validator(mode="after")
    def _said(self) -> "WorkDoneResultV2":
        closed = self.outcome in ("done", "already_done")
        if closed != (self.reason is None) or (self.outcome == "done" and self.decision_id is None):
            raise ValueError("an open Workstream has a reason, a new closure its decision")
        if not closed and self.decision_id is not None:
            raise ValueError("an open Workstream has no Done decision")
        return self


class WorkDoneResponse(_Wire):
    """`POST /v2/work/done`: one result per reviewed entry, in review order; ``complete``: every one is confirmed Done."""

    complete: bool
    results: list[WorkDoneResultV2] = Field(min_length=1)

    @model_validator(mode="after")
    def _all(self) -> "WorkDoneResponse":
        _check_named_once(self.results)
        if self.complete != all(r.outcome in ("done", "already_done") for r in self.results):
            raise ValueError("complete only when every result is confirmed Done")
        return self
