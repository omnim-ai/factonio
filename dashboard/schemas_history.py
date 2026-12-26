# The additive /v2 retry-history and Retry-limit wire models of `dashboard/schemas.py` (stdlib + Pydantic only, like
# it): a Unit's served `retry_limit` step (Design §8.1), the `POST /retry-decision` result and the owner's
# `rejection_choice` on one rejected review round are at the end.
#
# Never imported: `dashboard/schemas.py` is loaded by file path, so it runs this file in its own namespace after its
# shared bases (``_Wire``, ``_FINITE_WIRE``, ``StageStatusV2``, ``ToneV2``, ``ActionV2``, ``_non_blank_text``) and before the models
# that use these. The models below are therefore that module's own (its ``__module__``, ``__all__`` and OpenAPI).
# No module docstring: it would replace that module's ``__doc__``. The TYPE_CHECKING import is for mypy only.

from typing import TYPE_CHECKING, Any, Literal, Optional

from pydantic import Field, field_validator, model_validator

if TYPE_CHECKING:
    from dashboard.schemas import _FINITE_WIRE, _UNIT_STAGES, ActionV2, StageStatusV2, ToneV2, _non_blank_text, _Wire


def _ensure(model: Any, ok: bool, message: str) -> Any:  # `model_validator` tail: ``model``, else ValueError
    if not ok:
        raise ValueError(message)
    return model


# What a Card waits on or is stopped by, where its raw ``status`` / ``verdict`` does not say it (null: they do). Absent
# from an older backend. ``needs_input``: a question to the owner; ``awaiting``: a Design to approve.
DisplayStatusV2 = Literal["needs_input", "awaiting", "queued", "blocked"]
StageHintV2 = Literal["waiting", "blocked"]  # a pending stage with evidence; a failing stage nothing rejected
_HINTED = {"waiting": "pending", "blocked": "fail"}


def _check_stage_hints(hints: Optional[dict[str, StageHintV2]], spine: list[StageStatusV2]) -> None:
    statuses = dict(zip(_UNIT_STAGES, spine, strict=True))
    if any(statuses.get(stage) != _HINTED[hint] for stage, hint in (hints or {}).items()):
        raise ValueError("stage_hints: waiting only on a pending stage, blocked only on a failing one")


class RetrySummaryV2(_Wire):  # Build retries ``used`` of the effective ``limit`` (null: unknown, never max rounds), one mark per round, same-round ``reruns``
    used: int = Field(ge=0); limit: Optional[int] = Field(ge=0); rounds: list[StageStatusV2] = Field(min_length=1); reruns: int = Field(ge=0)

    @model_validator(mode="after")
    def _counted(self) -> "RetrySummaryV2":
        return _ensure(self, self.used + self.reruns > 0, "retry_summary is null when used and reruns are both zero")


class EarlierRunV2(_Wire):  # one earlier execution of a Card, oldest first: a short outcome word (never an error), its span
    label: str = Field(max_length=40); tone: ToneV2; active_seconds: Optional[int] = Field(ge=0)
    display_status: Optional[Literal["needs_input", "waiting"]] = None  # it asked the owner; it waited on a dependency
    _text = field_validator("label")(staticmethod(_non_blank_text))


class RunCountsV2(_Wire):  # the executions before a stage row's current one, in its round; the other two are among them
    restarts: int = Field(ge=0); crashed: int = Field(ge=0); waits: int = Field(ge=0)

    @model_validator(mode="after")
    def _within(self) -> "RunCountsV2":
        return _ensure(self, self.crashed + self.waits <= self.restarts, "crashed and waits must not exceed restarts")


class CrashStopV2(_Wire):  # the dispatcher blocked the Card after this many crashed runs; null once unblocked
    crashes: int = Field(ge=1)


class MechanicalRunV2(_Wire):  # one receipt: Harness hooks (never Formal or CI), Formal (null: not run), wall time (null: unknown)
    model_config = _FINITE_WIRE
    state: StageStatusV2; harness_passed: int = Field(ge=0); harness_total: int = Field(ge=0)
    formal: Optional[Literal["pass", "fail", "skipped"]]; duration_seconds: Optional[float] = Field(ge=0)

    @model_validator(mode="after")
    def _counts(self) -> "MechanicalRunV2":
        return _ensure(self, self.harness_passed <= self.harness_total, "harness_passed must not exceed harness_total")


class MechanicalRoundV2(MechanicalRunV2):
    earlier_runs: list[MechanicalRunV2]  # replaced same-round receipts, oldest first
    run_counts: Optional[RunCountsV2] = None  # absent from an older backend


class CardV2(_Wire):
    """One card of a round: server-inferred ``vendor`` / ``model_short`` and integer timers (``anchor_epoch_ms``:
    start of the open run of a running card; live seconds = ``active_seconds + (now - anchor) / 1000``)."""

    id: str; phase: Optional[str]; title: str; status: str; verdict: Optional[str]; vendor: Optional[str]
    model_short: Optional[str]; active_seconds: Optional[int]; anchor_epoch_ms: Optional[int]; panel_id: Optional[str]
    superseded: bool = False; earlier_runs: list[EarlierRunV2] = Field(default_factory=list)  # replaced by a later non-Panel Card of the same built-in check in its round; oldest first, absent from an older backend
    run_counts: Optional[RunCountsV2] = None; crash_stop: Optional[CrashStopV2] = None  # counts: null on a superseded Card
    display_status: Optional[DisplayStatusV2] = None


class RoundV2(_Wire):
    index: int; started_ms: Optional[int]; ended_ms: Optional[int]; duration_seconds: Optional[int]
    verdicts: dict[str, str]; cards: list[CardV2]; mechanical: Optional[MechanicalRoundV2] = None  # the round's governing receipt; absent from an older backend
    check_display: dict[str, Literal["needs_input", "blocked"]] = Field(default_factory=dict)  # verify phases a stopped governing check decides (no rejection)


RetryOutcomeV2 = Literal["complete_fix", "different_approach", "spec_conflict", "verification_problem"]
RetryLimitStateV2 = Literal["verify", "not_started", "assessment", "owner_decision", "build_allowed", "amendment",
                            "stopped"]
_DECIDED = ("build_allowed", "amendment", "stopped")
_NO_CARD = ("verify", "not_started")


class RetryLimitV2(_Wire):  # the served step: state words (<= 40) and one sentence (<= 160), composed by the server
    state: RetryLimitStateV2; status: StageStatusV2; label: str = Field(max_length=40); sentence: str = Field(max_length=160)
    featured: bool  # true while this step is what the Unit waits on
    _text = field_validator("label", "sentence")(staticmethod(_non_blank_text))


class RetryInventoryItemV2(_Wire):  # one fix-inventory row, each text field scrubbed and capped at 240 characters
    finding_ids: list[str] = Field(min_length=1); location: str = Field(max_length=240)
    violation: str = Field(max_length=240); fix: str = Field(max_length=240)


class RetryAssessmentV2(_Wire):  # outcome, why, recommendation and inventory only from a valid handoff
    card: CardV2; after_round: Optional[int] = Field(ge=1); outcome: Optional[RetryOutcomeV2]; outcome_label: Optional[str]
    why: Optional[str] = Field(max_length=600); recommendation: Optional[str] = Field(max_length=600)
    inventory: list[RetryInventoryItemV2] = Field(max_length=12); text_truncated: bool  # anything was cut

    @model_validator(mode="after")
    def _result(self) -> "RetryAssessmentV2":
        return _ensure(self, (self.outcome is None) == (self.outcome_label is None) == (self.recommendation is None)
                       and (self.outcome is not None or (self.why is None and not self.inventory)),
                       "outcome, its label, why, recommendation and inventory are served together, from a valid result")


class RetryDecisionV2(_Wire):  # the governing owner decision (Decision Trail row)
    id: str; choice: RetryOutcomeV2; choice_label: str; why: str = Field(max_length=4000); decided_ms: Optional[int]


class RetryLimitDetailV2(RetryLimitV2):  # the detail adds the assessment, the decision and the amendment Card
    assessment: Optional[RetryAssessmentV2]; decision: Optional[RetryDecisionV2]; amendment: Optional[CardV2]

    @model_validator(mode="after")
    def _consistent(self) -> "RetryLimitDetailV2":
        decided, carded = self.state in _DECIDED, self.state not in _NO_CARD
        return _ensure(self, (self.decision is not None) == decided and (self.assessment is not None or not carded
                       and self.assessment is None) and (self.amendment is None or decided),
                       "decision iff a decided state; no assessment before its Card; an amendment only after a decision")


class RetryDecisionResponseV2(_Wire):  # `POST /retry-decision` 201: the one recorded human decision
    ok: Literal[True]; decision_id: str; choice: RetryOutcomeV2; assessment_card_id: str; workstream: str
    unit: Optional[str] = None  # the explicit Unit; absent for the implicit one
    notified: bool  # the host accepted the wake of the Workstream's driving session (never proof of a Build)
    message: str  # what the owner reads: recorded, and whether to tell the Workstream's session to continue


class RejectionChoiceV2(_Wire):
    """The one owner choice open on a rejection item: ``review`` (its kind and round, one line), ``terms``
    (server-rendered review text) and the Dashboard-only ``action`` confirmed at ``review_path`` (on the signed-in Hermes Dashboard). Never part of the item's ``actions``."""

    review_path: str = Field(pattern=r"^/factonio\?rejection=[A-Za-z0-9_-]+&version=[A-Za-z0-9_-]+$")
    review: str = Field(min_length=1); terms: str; action: ActionV2

    @model_validator(mode="after")
    def _confirmable(self) -> "RejectionChoiceV2":
        act = self.action
        return _ensure(self, bool(self.terms.strip()) and act.enabled and act.confirmation == "confirm" and not act.inputs
                       and act.accepts_idempotency_key and set(act.pins) == {"workstream", "choice", "version", "intent"}
                       and act.kind == {"dismiss": "dismiss_rejection", "undo": "undo_rejection_dismissal"}.get(
                           str(act.pins["choice"])), "a rejection choice is one enabled confirmation with its exact pins")


class RejectionDecisionResponse(_Wire):  # `POST /v2/inbox/{item_id}/rejection`: 201 recorded, 200 the original replayed
    ok: Literal[True]; decision_id: str; choice: Literal["dismiss", "undo"]; replayed: bool


class InterventionAnswerV2(_Wire): option_id: str; label: str  # the owner's saved answer to a question whose Card is still blocked


class WorkerAnswerRequest(_Wire):  # `POST /v2/inbox/{item_id}/answer`: the served pins of one action, confirmed
    request_key: str; op: Literal["answer", "resume"]; intent: str; option_id: Optional[str] = None; confirmed: Literal[True]


class WorkerAnswerResponse(_Wire): ok: Literal[True]  # the answer is saved and its Card resumed (queued, not yet running)
