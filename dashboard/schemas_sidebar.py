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
    from dashboard.schemas import _UNIT_STAGES, ActionV2, RetryOutcomeV2, UnitStageV2, _ensure, _Wire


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


class UnitSidebarV2(_Wire):
    created_ms: Optional[int] = Field(ge=0)
    pr_status: Literal["open", "draft", "merged", "closed", "branch", "none", "unknown"]
    stages: list[SidebarStageV2]; rounds: SidebarRoundsV2; reviewers: SidebarReviewersV2
    diff: Optional[SidebarDiffV2]  # as last read, null: unknown; never part of ``revision``
    revision: str  # names the evidence shown: a different one replaces it

    @model_validator(mode="after")
    def _ordered(self) -> "UnitSidebarV2":
        if tuple(s.stage for s in self.stages) != _UNIT_STAGES:
            raise ValueError("stages must be the 4 unit stages in order")
        return self


class DesignReviewV2(_Wire):  # what a Design's newest hand-off names, as found now; it grants nothing and no action depends on it
    state: Literal["reviewable", "missing", "stale", "unknown"]
    run_id: Optional[int]  # the run that handed it over: a different one replaces what was reviewed
    notes: Optional[str]; previews: list[str]  # file names in the Design's own directory, only when reviewable
    revision: Optional[str]  # of the named files at this read: another or null ends an earlier offer; no proof of what was handed over

    @model_validator(mode="after")
    def _proven(self) -> "DesignReviewV2":
        shown = (None not in (self.run_id, self.notes, self.revision) and bool(self.previews)) if self.state == "reviewable" \
            else self.notes is None and not self.previews
        return _ensure(self, shown, "only a reviewable design names its notes and previews, with its hand-off and revision")


class SidebarQuestionV2(_Wire):  # one decision; review_item_id: the built-in rejection the same decision is about
    item_id: str = Field(min_length=1); review_item_id: Optional[str]
    question: str = Field(min_length=1); happened: str = Field(min_length=1)
    remaining: str = Field(min_length=1); why_now: str = Field(min_length=1)
    review_key: Optional[str]  # the Unit's ``retry_review`` this question is about; it grants nothing
    design_review: Optional[DesignReviewV2]  # of a Design question only


class InboxSidebarV2(_Wire):  # every needs-you item once, in inbox order; outside_count: session scope only
    count: int = Field(ge=0); outside_count: Optional[int] = Field(ge=0); questions: list[SidebarQuestionV2]


class RetryOptionV2(_Wire):  # one reviewed choice; current / proposed: a verified replacement, both or neither
    action: ActionV2; current: Optional[str]; proposed: Optional[str]
    suggested_why: Optional[str]; suggested_by: Optional[str]

    @model_validator(mode="after")
    def _reviewed(self) -> "RetryOptionV2":
        return _ensure(self, self.action.kind == "record_retry_decision" and "terms_digest" in self.action.pins
                       and (self.current is None) == (self.proposed is None)
                       and (self.action.enabled or self.suggested_why is None and self.suggested_by is None),
                       "a reviewed choice pins its terms, shows a whole replacement and suggests only what is open")


class RetryFixV2(_Wire):  # one row of the fix list, every text exactly as the assessment recorded it
    finding_ids: list[str] = Field(min_length=1); location: str; violation: str; fix: str


class RetryReviewV2(_Wire):  # full_inventory: all of what ``complete_fix`` binds; null: none, withheld or an older backend
    review_key: str = Field(min_length=1); options: list[RetryOptionV2] = Field(min_length=1)
    full_inventory: Optional[list[RetryFixV2]] = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _whole(self) -> "RetryReviewV2":
        open_ = any(o.action.enabled and o.action.pins.get("choice") == "complete_fix" for o in self.options)
        return _ensure(self, not open_ or self.full_inventory is not None or "full_inventory" not in self.model_fields_set,
                       "complete_fix is open only beside its whole fix list")


class DecisionTargetV2(_Wire):  # exactly what the stored decision names; null: it does not record it
    repo: Optional[str]; workstream: str; unit: Optional[str]; card_id: Optional[str]; change_id: Optional[int | str]
    base_branch: Optional[str]; head_sha: Optional[str]; round: Optional[int] = Field(ge=1); review_ids: list[str]


class DecisionReceiptV2(_Wire):  # one stored owner decision; it never says that work started
    decision_id: str = Field(min_length=1); kind: Literal["retry", "review_override", "specialist_override", "design"]
    choice: RetryOutcomeV2 | Literal["countersign", "countersign_specialists", "approve_design", "request_design_revision"]
    why: Optional[str]  # the owner's own words, null when the record does not prove they are
    target: DecisionTargetV2; assessment_card_id: Optional[str]; expected_run_id: Optional[int]
    terms_digest: Optional[str]; instructions: Optional[str]


def _check_questions(sidebar: Optional[InboxSidebarV2], pending: list[str], session: bool) -> None:
    if sidebar is None:  # an older backend
        return
    shown = [i for q in sidebar.questions for i in (q.item_id, q.review_item_id) if i is not None]
    if sidebar.count != len(sidebar.questions) or sorted(shown) != sorted(pending) or (sidebar.outside_count is not None) != session:
        raise ValueError("sidebar asks about every needs-you item exactly once, and counts outside a session only")
