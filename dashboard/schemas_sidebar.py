# The additive /v2 Unit ``sidebar`` wire models of `dashboard/schemas.py` (stdlib + Pydantic only, like it): one object,
# the same on a Workstream's summary row and in its detail (`projections/sidebar.py` decides every value).
#
# Never imported: `dashboard/schemas.py` is loaded by file path, so it runs this file in its own namespace after its
# shared base ``_Wire`` and before the models that use these. The models below are therefore that module's own (its
# ``__module__``, ``__all__`` and OpenAPI). No module docstring: it would replace that module's ``__doc__``. The
# TYPE_CHECKING import is for mypy only. Null always means unknown or not applicable, never zero.

from typing import TYPE_CHECKING, Literal, Optional

from pydantic import Field, model_validator

if TYPE_CHECKING:
    from dashboard.schemas import _UNIT_STAGES, UnitStageV2, _Wire


SidebarStageStatusV2 = Literal["pending", "running", "pass", "fail", "warn", "skipped", "needs_input", "unknown"]


class SidebarStageV2(_Wire):  # pending: not reached in this round; unknown: reached, but nothing records how it went
    stage: UnitStageV2; status: SidebarStageStatusV2
    started_ms: Optional[int] = Field(ge=0); ended_ms: Optional[int] = Field(ge=0); duration_seconds: Optional[int] = Field(ge=0)


class SidebarBoxV2(_Wire):  # round: a past one only happened; assessment: after round ``index``; remaining: allowed, not started
    kind: Literal["round", "assessment", "remaining"]; index: int = Field(ge=1)
    result: Optional[SidebarStageStatusV2]; current: bool

    @model_validator(mode="after")
    def _result(self) -> "SidebarBoxV2":
        if (self.result is None) != (self.kind != "assessment" and not self.current) or self.current and self.kind == "remaining":
            raise ValueError("only the current round and an assessment have a result, and a remaining round is never current")
        return self


class SidebarRoundsV2(_Wire):  # allowed: the Retry limit plus one; hidden: older boxes left out; description: the strip in words
    current: Optional[int] = Field(ge=1); allowed: Optional[int] = Field(ge=1); label: str; description: str
    hidden: int = Field(ge=0); boxes: list[SidebarBoxV2]


class SidebarReviewerV2(_Wire):  # accepted: a rejection the owner countersigned (its verdict stays); blocks: holds landing now
    id: str; name: str; role: str; state: str; verdict: Optional[str]; label: str; blocks: bool; accepted: bool
    active_seconds: Optional[int] = Field(ge=0); anchor_epoch_ms: Optional[int] = Field(ge=0)
    first_finding: Optional[str]; more_count: int = Field(ge=0)


class SidebarReviewersV2(_Wire):  # items null: who must review cannot be told (``state`` says why); empty: nobody does
    state: str; passed: Optional[int] = Field(ge=0); total: Optional[int] = Field(ge=0); items: Optional[list[SidebarReviewerV2]]

    @model_validator(mode="after")
    def _totals(self) -> "SidebarReviewersV2":
        if (self.passed, self.total) != ((None, None) if self.items is None else (
                sum(1 for i in self.items if i.state == "pass" or i.accepted), len(self.items))):
            raise ValueError("passed and total count the served items, and are null without them")
        return self


class SidebarDiffV2(_Wire):  # added / removed / files: the whole Change; generated: its lines in generated files, null: not read
    added: int = Field(ge=0); removed: int = Field(ge=0); files: int = Field(ge=0); generated: Optional[int] = Field(ge=0)


SidebarFilterV2 = Literal["you", "stop", "move", "wait"]
SidebarMarkV2 = Literal["you", "stop", "move", "wait", "park", "unknown", "open", "closed", "done"]  # most urgent first


class SidebarStateV2(_Wire):  # one situation in words; since_ms null: no clock was recorded; affected_units: whom a shared cause holds
    mark: SidebarMarkV2; phrase: str = Field(min_length=1); reason: Optional[str]
    since_ms: Optional[int] = Field(ge=0); affected_units: list[str]


class SidebarRowV2(_Wire):  # one situation of a Workstream outside its Units, or one cause several of them share
    id: str; item_id: Optional[str]  # item_id: the `GET /v2/inbox` item it asks about
    state: SidebarStateV2; filters: list[SidebarFilterV2]


class WorkstreamSidebarV2(_Wire):  # not_started_count null: no plan says how many Units there will be
    state: SidebarStateV2; header_mark: SidebarMarkV2; merged_count: int = Field(ge=0); not_started_count: Optional[int] = Field(ge=0)
    rows: list[SidebarRowV2]; group: Literal["active", "left_open", "done"]; filters: list[SidebarFilterV2]


class SidebarTallyV2(_Wire): you: int = Field(ge=0); stop: int = Field(ge=0); move: int = Field(ge=0); wait: int = Field(ge=0)
class SidebarTalliesV2(_Wire): active: SidebarTallyV2; all: SidebarTallyV2


class SidebarTotalsV2(_Wire):  # over every page; active: the Workstreams that are not Done
    active: int = Field(ge=0); all: int = Field(ge=0); tallies: SidebarTalliesV2


class UnitSidebarV2(_Wire):
    created_ms: Optional[int] = Field(ge=0)
    pr_status: Literal["open", "draft", "merged", "closed", "branch", "none", "unknown"]
    stages: list[SidebarStageV2]; rounds: SidebarRoundsV2; reviewers: SidebarReviewersV2
    diff: Optional[SidebarDiffV2]  # as last read, null: unknown; never part of ``revision``
    revision: str  # names the evidence shown: a different one replaces it
    # What it is doing now, the fold it belongs to and the filters it is under (none: a row of the Workstream is).
    # Every entry of one Unit says the same, and `SidebarTotalsV2` counts that Unit once.
    state: Optional[SidebarStateV2] = None; group: Optional[Literal["current", "done", "closed"]] = None
    filters: Optional[list[SidebarFilterV2]] = None

    @model_validator(mode="after")
    def _ordered(self) -> "UnitSidebarV2":
        if tuple(s.stage for s in self.stages) != _UNIT_STAGES:
            raise ValueError("stages must be the 4 unit stages in order")
        return self
