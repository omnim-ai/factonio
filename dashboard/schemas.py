"""Pydantic wire schemas of the dashboard API, the single source of `src/desktop/types/api.generated.ts`.

Stdlib + Pydantic only (no `factonio`, no `fastapi`): `dashboard/plugin_api.py` and `tools/generate_api_types.py`
both load this file by path; it loads its Insights part `schemas_insights.py` the same way. Regenerate the TypeScript after any edit: `python3 tools/generate_api_types.py`.
"""

import importlib.util
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

__all__ = [
    "API_VERSION", "StatusResponse", "ActionDescriptor", "ActionInputV2", "ActionV2", "V2ErrorDetail", "V2Error",
    "TaxonomyDecisionType", "TaxonomyResult", "TaxonomyEntry", "TaxonomyPhase", "TaxonomyResponse", "ChangeEvent",
    "EventsResponse", "PolicyFieldV2", "ModelFieldV2", "PolicyDefaultsV2", "RepoHarnessV2", "SpecialistPolicySummaryV2", "SpecialistModelV2",
    "SpecialistResolvedModelV2", "SpecialistPolicyReviewerV2", "SpecialistPolicyV2", "RepoV2", "RepoDetailV2", "ReposResponse",
    "VerifyPanelMemberV2", "VerifyPanelV2", "WatchdogPolicyV2", "OtlpEndpointV2", "TelemetryPolicyV2", "DoctorCheckV2",
    "DoctorSummaryV2", "PolicyResponse", "LedgerItem", "LedgerFacets", "LedgerResponse", "TrailDecisionResponseV2",
    "InsightsPassTally", "InsightsEscapes", "InsightsRetries", "InsightsBucket", "InsightsTile",
    "InsightsPhaseDuration", "InsightsResponse", "InsightsPerformancePoint", "InsightsPerformanceSeries",
    "InsightsPerformance", "InsightsPerformanceResponse", "InsightsDetailGroup", "InsightsDetailContributor",
    "InsightsDetailResponse", "InsightsCallDistribution", "InsightsHookTiming", "InsightsContributorResponse",
    "FramingV2", "UnitNeedRefV2", "FramingActiveV2", "FramingLatestV2",
    "QueueParentV2", "QueueReasonV2", "DependencyNodeV2", "DependencyPlanV2", "CiFreshnessV2",
    "FramingStepV2", "UnitSummaryV2", "WorkstreamNeedV2", "WorkstreamSummaryV2", "WorkstreamListResponse", "StageV2",
    "CheckV2", "MergeGateCellV2", "MergeGateV2", "ChangeV2", "CardV2", "RoundV2", "PanelLaneV2", "PanelV2",
    "CountersignV2", "SpecialistAttemptV2", "SpecialistRerunRequest", "SpecialistRerunResponse", "SpecialistRerunErrorDetail", "SpecialistRerunError",
    "EarlierRunV2", "RunCountsV2", "CrashStopV2", "MechanicalRunV2", "MechanicalRoundV2", "RetrySummaryV2", "SpecialistReviewerV2",
    "SpecialistRoundV2", "SpecialistHistoryV2", "SpecialistReviewV2", "RetryV2", "UnitDetailV2", "ArenaV2",
    "PauseRunningV2", "PauseForgeOperationV2", "WorkstreamPauseV2", "WorkstreamDetailResponse", "PauseResponse",
    "ResumeInvalidatedV2", "ResumeStartedV2", "ResumeResponse", "AttentionPreviewV2",
    "AttentionSummaryV2", "InboxItemV2", "InboxResponse", "V2RefreshResponse", "EvidenceDraftFlagV2",
    "EvidenceDraftRequest", "EvidenceDraftRowV2", "UnverifiedClaimV2", "DraftSourceV2", "EvidenceDraftV2",
    "DraftModelV2", "EvidenceDraftResponse", "InterventionOptionV2", "InterventionRecommendationV2",
    "InterventionConditionV2", "InterventionParkedV2", "InterventionResponseV2", "InterventionV2",
    "InterventionMessageV2", "InterventionAttemptV2", "InterventionEvidenceV2", "InterventionRunV2",
    "InterventionCommentV2", "InterventionClosedV2", "InterventionPriorDecisionV2", "InterventionPriorV2",
    "InterventionMetaV2", "InterventionDetailResponse", "InterventionRecheckResponse", "RetryLimitV2",
    "RetryInventoryItemV2", "RetryAssessmentV2", "RetryDecisionV2", "RetryLimitDetailV2", "RetryDecisionResponseV2",
    "UnitSidebarV2", "SidebarStageV2", "SidebarBoxV2", "SidebarRoundsV2", "SidebarReviewerV2", "SidebarReviewersV2", "SidebarDiffV2",
    "DesignReviewV2", "SidebarQuestionV2", "InboxSidebarV2", "RetryOptionV2", "RetryFixV2", "RetryReviewV2", "DecisionTargetV2", "DecisionReceiptV2",
    "RejectionChoiceV2", "RejectionDecisionResponse", "InterventionAnswerV2", "WorkerAnswerRequest", "WorkerAnswerResponse",
    "DecisionSupportV1", "DecisionSupportReportV1", "DecisionHostChoiceV1", "DecisionHostReceiptV1",
    "DecisionHostProbeV1", "DecisionHostProbeResponse", "DecisionHostChoiceResponse", "ResourceHolderV2", "ResourceWaiterV2", "ResourceLimitV2",
    "ResourcePoolV2", "ResourcesResponse", "ResourcePreviewRequest", "ResourceConfirmRequest", "ResourceReplacementResponse",
    "WorkItemRefV2", "WorkProgressV2", "WorkRowV2", "WorkGroupV2", "WorkOutsideV2", "WorkActiveResponse", "WorkWeekV2", "WorkAllResponse", "WorkUnitRefV2", "WorkPlannedV2", "WorkViewV2",
    "PlanDecisionRequest", "PlanDecisionResponse", "PromiseApprovalRequest", "PromiseApprovalResponse", "MergeOnlyLimitRequest", "MergeOnlyLimitResponse",
]

# Bumped only on an authorized breaking change; additive fields and capabilities keep it.
API_VERSION: Final = 1

_WIRE = ConfigDict(extra="forbid", strict=True)


class _Wire(BaseModel):
    """Base of every wire model: unknown keys are rejected and nothing is coerced."""

    model_config = _WIRE


def _non_blank(value: Optional[str], field: str) -> None:
    if value is None or not value.strip():
        raise ValueError(f"{field} must be a non-blank string")
    if any(ord(ch) < 32 or ord(ch) == 0x7F for ch in value):
        raise ValueError(f"{field} must not contain NUL or control characters")


def _non_blank_text(value: str, info: ValidationInfo) -> str:
    """`field_validator` body: the validated field must be non-blank text without control characters."""
    _non_blank(value, str(info.field_name))
    return value


def _check_endpoint(value: str) -> str:
    if not value.startswith("/") or value.startswith("//") or "\\" in value:
        raise ValueError("endpoint must be a path starting with a single '/' (relative to /api/plugins/factonio)")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 0x7F for ch in value):
        raise ValueError("endpoint must not contain whitespace or control characters")
    if ".." in value.split("?", 1)[0].split("/"):
        raise ValueError("endpoint must not contain '..' path segments")
    return value


def _check_disabled_reason(enabled: bool, reason: Optional[str]) -> None:
    if enabled and reason is not None:
        raise ValueError("disabled_reason must be null when enabled is true")
    if not enabled:
        _non_blank(reason, "disabled_reason")


InboxKindV2 = Literal["land_change", "approve_design", "approve_harness", "reply_blocked", "review_rejection",
                      "publish_change", "audit_finding", "specialist_rejection", "retry_limit_decision", "plan_decision", "merge_only_limit"]
InboxLaneV2 = Literal["needs_you", "handled", "maintenance"]
INBOX_PREVIEW_MAX: Final = 5


class AttentionPreviewV2(_Wire): kind: InboxKindV2; title: str


class AttentionSummaryV2(_Wire):
    """Needs-you item count, live running cards, open audit findings in scope (never needs-you), first needs-you items."""

    need_you_count: int = Field(ge=0)
    running_count: int = Field(ge=0)
    audit_count: int = Field(ge=0)
    preview: list[AttentionPreviewV2]
    outside_need_you_count: Optional[int] = Field(ge=0)  # session scope: global needs-you minus this session's
    maintenance_count: int = Field(ge=0)  # ``maintenance`` lane items (never needs-you)

    @model_validator(mode="after")
    def _bounded(self) -> "AttentionSummaryV2":
        if len(self.preview) != min(self.need_you_count, INBOX_PREVIEW_MAX):
            raise ValueError(f"preview holds the first min(need_you_count, {INBOX_PREVIEW_MAX}) needs-you items")
        return self


if TYPE_CHECKING:
    from dashboard.schemas_status import (DecisionHostChoiceResponse, DecisionHostChoiceV1, DecisionHostProbeResponse, DecisionHostProbeV1,
                                          DecisionHostReceiptV1, DecisionSupportReportV1, DecisionSupportV1, StatusResponse)
with open(__file__.removesuffix("schemas.py") + "schemas_status.py", encoding="utf-8") as _status: exec(compile(_status.read(), _status.name, "exec"))  # by path, like schemas_history.py below


class ActionDescriptor(_Wire):
    """A server-decided action: clients render it and POST `pins` back opaquely, never re-deriving eligibility."""

    kind: str  # open enum: clients ignore kinds they do not know
    label: str; enabled: bool; disabled_reason: Optional[str]
    endpoint: str  # relative to /api/plugins/factonio
    pins: dict[str, str | int | bool | None]

    _text = field_validator("kind", "label")(staticmethod(_non_blank_text))
    _relative_endpoint = field_validator("endpoint")(staticmethod(_check_endpoint))

    @model_validator(mode="after")
    def _disabled_reason_iff_disabled(self) -> "ActionDescriptor":
        _check_disabled_reason(self.enabled, self.disabled_reason)
        return self


# --- /v2 ---------------------------------------------------------------------------------------------------------

if TYPE_CHECKING:
    from dashboard.schemas_actions import (ActionInputV2, ActionV2, MergeOnlyLimitRequest, MergeOnlyLimitResponse, PlanDecisionRequest,
                                           PlanDecisionResponse, PromiseApprovalRequest, PromiseApprovalResponse, SpecialistAttemptV2,
                                           SpecialistRerunError, SpecialistRerunErrorDetail, SpecialistRerunRequest, SpecialistRerunResponse)
with open(__file__.removesuffix("schemas.py") + "schemas_actions.py", encoding="utf-8") as _actions: exec(compile(_actions.read(), _actions.name, "exec"))  # by path, like schemas_history.py below


class V2ErrorDetail(_Wire):
    code: Literal["invalid_request", "not_found", "conflict", "forbidden", "store_unavailable", "busy", "not_recheckable",
                  "stale_snapshot", "resume_pending", "answer_saved"]
    message: str


class V2Error(_Wire):
    """Every `/v2` error body: ``{"detail": {"code", "message"}}`` (never FastAPI's list-shaped 422)."""

    detail: V2ErrorDetail


class TaxonomyDecisionType(_Wire):
    code: str; label: str
    category: Literal["human", "gate", "lifecycle", "verification", "audit", "system"]
    importance: Literal["routine", "key", "attention"]; aliases: list[str]


class TaxonomyResult(_Wire): code: str; label: str; tone: Literal["ok", "bad", "warn", "info", "muted"]
class TaxonomyEntry(_Wire): code: str; label: str
class TaxonomyPhase(_Wire): code: str; label: str


class TaxonomyResponse(_Wire):
    """`GET /v2/meta/taxonomy`: every label, category and tone clients render (never hardcoded client-side)."""

    version: str; decision_types: list[TaxonomyDecisionType]; results: list[TaxonomyResult]
    categories: list[TaxonomyEntry]; stages: list[TaxonomyEntry]; workstream_statuses: list[TaxonomyEntry]
    inbox_kinds: list[TaxonomyEntry]
    inbox_lanes: list[TaxonomyEntry]  # `InboxLaneV2` codes in inbox order and their labels
    merge_states: list[TaxonomyEntry]  # `MergeStateV2` codes in Merge Gate order and their labels
    intervention_types: list[TaxonomyEntry] = []  # `InterventionV2.type` codes and labels (absent: older backend)
    phases: list[TaxonomyPhase]  # exactly the phases `POST /v2/trail/decisions` accepts
    card_phases: list[TaxonomyEntry]  # every card phase code (`define` .. `verify-formal`) and its label
    evidence_keys: list[str]  # the evidence keys that name a verifiable artifact (one closes a finding)

    @model_validator(mode="after")
    def _aliases_disjoint(self) -> "TaxonomyResponse":
        codes = [t.code for t in self.decision_types]
        aliases = [a for t in self.decision_types for a in t.aliases]
        if len(set(codes)) != len(codes) or len(set(aliases)) != len(aliases) or set(codes) & set(aliases):
            raise ValueError("decision codes and aliases must be unique and disjoint")
        return self


class ChangeEvent(_Wire):
    seq: int; entity: str  # open enum: workstream | inbox | trail | repos | policy | insights | status
    id: str; version: str  # id: a workstream slug, a repo slug or "*"


class EventsResponse(_Wire):
    """`GET /v2/events`: changes after ``since`` in strictly increasing ``seq`` order, plus the next cursor."""

    cursor: str; reset: bool; events: list[ChangeEvent]

    @model_validator(mode="after")
    def _increasing(self) -> "EventsResponse":
        seqs = [e.seq for e in self.events]
        if any(b <= a for a, b in zip(seqs, seqs[1:], strict=False)):
            raise ValueError("event seq must be strictly increasing")
        if self.reset and self.events:
            raise ValueError("a reset response carries no events")
        return self


# --- /v2 repositories and policy ---------------------------------------------------------------------------------

PolicySource = Literal["repo", "global", "default", "invalid"]


class PolicyFieldV2(_Wire):
    """One inheritable setting: the stored ``value`` at this level, the ``inherited`` one, the ``effective`` one and
    where it comes from (precedence repo > global > default; ``invalid`` fails closed, ``ask`` for approval policies)."""

    value: str | int | None; inherited: str | int | None; effective: str | int | None; source: PolicySource


class ModelFieldV2(_Wire):
    """One phase model: ``{value, inherited, effective, source}`` plus its vendor family, short model id and read-only
    reasoning effort (a level or ``None``; ``reasoning_effort_source`` ``invalid`` when the stored value is rejected)."""

    value: Optional[str]; inherited: Optional[str]; effective: Optional[str]; source: PolicySource
    vendor: Optional[str]; model_short: Optional[str]; reasoning_effort: Optional[str]
    reasoning_effort_source: PolicySource


class _PolicyFieldsV2(_Wire):
    """Every inheritable repository setting; the approval policies never resolve to ``auto`` by a fallback."""

    merge_policy: PolicyFieldV2; merge_method: PolicyFieldV2; publish_policy: PolicyFieldV2
    max_retries: PolicyFieldV2; gate_verify_on_ci: PolicyFieldV2; overlap_rebase_policy: PolicyFieldV2
    default_rigor: PolicyFieldV2; design_provider: PolicyFieldV2; design_approval: PolicyFieldV2
    o11y_check: PolicyFieldV2; flag_audit: PolicyFieldV2

    @model_validator(mode="after")
    def _never_auto_by_fallback(self) -> "_PolicyFieldsV2":
        for name in ("merge_policy", "publish_policy", "design_approval"):
            field = getattr(self, name)
            if field.effective not in ("ask", "auto") or (field.source == "invalid" and field.effective != "ask"):
                raise ValueError(f"{name} must resolve to ask or auto, and to ask when invalid")
        return self


class PolicyDefaultsV2(_PolicyFieldsV2):
    """Every inheritable repository setting at the global level."""


_HEX: Final = frozenset("0123456789abcdef")


class RepoHarnessV2(_Wire):
    """`GET /v2/repos/{slug}/harness`: the live `.factonio/` command digest vs the owner-approved one (read-only)."""

    present: bool; approved: bool; reason: Optional[str]; live_digest: Optional[str]; approved_digest: Optional[str]
    approved_digests: list[str]; approved_at: Optional[str]; approved_by: Optional[str]; commands: list[str]
    added_commands: list[str]; removed_commands: list[str]; actions: list[ActionV2]

    @model_validator(mode="after")
    def _consistent(self) -> "RepoHarnessV2":
        if self.approved and (self.reason is not None or self.live_digest is None
                              or self.live_digest != self.approved_digest):
            raise ValueError("an approved harness has no reason and its live digest equals the approved digest")
        digests = self.approved_digests
        if digests != sorted(set(digests)) or not all(len(d) == 64 and set(d) <= _HEX for d in digests):
            raise ValueError("approved_digests are sorted unique full lowercase SHA-256 digests")
        if (self.approved_digest is None) != (not digests) or (self.approved_digest is not None
                                                                 and self.approved_digest not in digests):
            raise ValueError("approved_digest is one of approved_digests, and null exactly when there are none")
        if not self.approved and not self.reason:
            raise ValueError("an unapproved harness carries its reason")
        return self


# Specialist reviewer policy (#471): counts on every `GET /v2/repos` item, the full policy on `GET /v2/repos/{slug}`.
class SpecialistPolicySummaryV2(_Wire): required_count: int = Field(ge=0); advisory_count: int = Field(ge=0); required_policy_revision: Optional[str]; valid: bool
class SpecialistModelV2(_Wire): selection: Literal["inherit", "chosen"]; provider: Optional[str] = None; model: Optional[str] = None; reasoning_effort: Optional[str] = None
class SpecialistResolvedModelV2(_Wire): provider: Optional[str]; model: Optional[str]; reasoning_effort: Optional[str]; source: Optional[str]
class SpecialistPolicyReviewerV2(_Wire): id: str; name: str; role: Literal["required", "advisory"]; brief: str; brief_sha256: str; model: SpecialistModelV2; resolved_model: SpecialistResolvedModelV2
class SpecialistPolicyV2(_Wire):  # an invalid stored policy is ``valid: false`` with its ``error`` and no reviewers, never empty
    valid: bool; error: Optional[str]; policy_digest: Optional[str]; required_policy_revision: Optional[str]; editable: bool
    edit_disabled_reason: Optional[str]; reviewers: list[SpecialistPolicyReviewerV2]


class RepoV2(_PolicyFieldsV2):
    """`GET /v2/repos` item: one registered repository (never its checkout path), its settings first."""

    slug: str; repo: Optional[str]; forge: Optional[str]; host: Optional[str]; url: Optional[str]
    default_branch: Optional[str]; has_required_checks: bool; models: dict[str, ModelFieldV2]; harness: RepoHarnessV2
    specialist_policy_summary: Optional[SpecialistPolicySummaryV2] = None  # absent from an older backend


class RepoDetailV2(RepoV2):
    """`GET /v2/repos/{slug}`: the `GET /v2/repos` item plus the full specialist reviewer policy."""

    specialist_policy: Optional[SpecialistPolicyV2] = None  # absent from an older backend


class ReposResponse(_Wire):
    """`GET /v2/repos`: every registered repository plus the global defaults they inherit."""

    repos: list[RepoV2]; defaults: PolicyDefaultsV2


class VerifyPanelMemberV2(_Wire): label: str; vendor: Optional[str]; model_short: Optional[str]; reasoning_effort: Optional[str]
class VerifyPanelV2(_Wire): source: PolicySource; valid: bool; warning: Optional[str]; advisories: list[str]; members: list[VerifyPanelMemberV2]
class WatchdogPolicyV2(_Wire): interval_minutes: int; stale_heartbeat_minutes: int; initial_progress_minutes: int
class DoctorCheckV2(_Wire): name: str; ok: bool
class DoctorSummaryV2(_Wire): ok: bool; failing: list[str]; warnings_count: int; checks: list[DoctorCheckV2]  # path-free: no ``detail``


class OtlpEndpointV2(_Wire):
    """Global OTLP collector: ``value`` only when valid (an invalid one is never echoed), ``effective`` its traces URL."""

    value: Optional[str]; effective: Optional[str]; source: Literal["global", "default", "invalid"]


class TelemetryPolicyV2(_Wire):
    """Trace export (OTLP), server-resolved, fail-closed: never a file path, bad endpoint or header (only a count)."""

    otlp_export: PolicyFieldV2; otlp_endpoint: OtlpEndpointV2; file_sink: Literal["default", "custom", "invalid"]
    sinks: list[Literal["file", "http"]]; auth_header_env: list[str]; auth_headers_configured: int
    warnings: list[str]


class PolicyResponse(_Wire):
    """`GET /v2/policy`: global defaults, phase models, Verification Panel, precedence, watchdog, trace export, Doctor."""

    defaults: PolicyDefaultsV2; phase_models: dict[str, ModelFieldV2]; verify_panel: VerifyPanelV2
    precedence: list[str]; watchdog: WatchdogPolicyV2; telemetry: TelemetryPolicyV2; doctor: DoctorSummaryV2


class LedgerItem(_Wire):
    """One `trail.db` decision as the `/v2` ledger renders it: taxonomy-classified, flagged, host paths removed."""

    id: str; ts: str
    ts_ms: Optional[int]
    code: str
    canonical_code: str
    label: str
    category: Literal["human", "gate", "lifecycle", "verification", "audit", "system"]
    importance: Literal["routine", "key", "attention"]
    kind: str  # open enum: note | correction | override | decision
    result: Optional[str]
    result_label: str
    result_tone: Literal["ok", "bad", "warn", "info", "muted"]
    actor: str
    actor_kind: str  # open enum: human | system
    workstream: Optional[str]
    repo: Optional[str]
    repo_registered: bool
    card_id: Optional[str]
    phase: Optional[str]  # the stored row phase (historical codes such as ``implement`` included)
    why: str
    evidence: dict[str, Any]
    supersedes_id: Optional[str]
    superseded_by: list[str]
    is_superseded: bool
    flagged: bool
    flag_kinds: list[str]
    finding_resolution: Optional[Literal["correction", "note_only"]] = None  # how a flagged row's finding closes

    @model_validator(mode="after")
    def _consistent(self) -> "LedgerItem":
        if self.is_superseded != bool(self.superseded_by) or self.flagged != bool(self.flag_kinds) \
                or self.flagged != (self.finding_resolution is not None):
            raise ValueError("is_superseded / flagged / finding_resolution must agree with superseded_by / flag_kinds")
        return self


class LedgerFacets(_Wire):
    """Counts over the whole filtered ledger (one read snapshot); rows without a repository are not in ``by_repo``."""

    by_category: dict[str, int]; by_repo: dict[str, int]; by_result_tone: dict[str, int]; by_actor_kind: dict[str, int]


class EvidenceDraftFlagV2(_Wire): model_configured: bool  # whether `Draft from session` may call a model


class LedgerResponse(_Wire):
    """`GET /v2/trail`: a newest-first keyset page; follow ``next_cursor`` (as ``before``) while ``has_more``."""

    items: list[LedgerItem]
    next_cursor: Optional[str]
    has_more: bool
    total_count: int
    facets: LedgerFacets
    evidence_draft: EvidenceDraftFlagV2

    @model_validator(mode="after")
    def _cursor_iff_more(self) -> "LedgerResponse":
        if self.has_more != (self.next_cursor is not None) or self.total_count < len(self.items):
            raise ValueError("next_cursor is set iff has_more, and total_count covers the page")
        return self


class TrailDecisionResponseV2(_Wire):
    """`POST /v2/trail/decisions`: the recorded row (``201``), or the stored row of a replayed idempotency key."""

    ok: bool; decision: LedgerItem; replayed: bool


# `POST /v2/trail/evidence-draft` (read-only): grounded rows only, every ``value`` literally in its ``quote``.
class EvidenceDraftRequest(_Wire): decision_id: str
class EvidenceDraftRowV2(_Wire): key: str; value: str; source: str; ref: str; quote: str; confidence: Literal["high", "medium", "low"]
class UnverifiedClaimV2(_Wire): claim: str; reason: str
class DraftSourceV2(_Wire): kind: str; available: bool; reason: Optional[str]  # kind: open enum (trail | card | session | model)
class EvidenceDraftV2(_Wire): kind: Literal["correction", "note"]; phase: str; why: str; evidence: list[EvidenceDraftRowV2]
class DraftModelV2(_Wire): slot: str; model_short: str
class EvidenceDraftResponse(_Wire):
    decision_id: str; status: Literal["drafted", "partial", "nothing_found"]; closes_finding: bool; draft: EvidenceDraftV2
    unverified: list[UnverifiedClaimV2]; sources: list[DraftSourceV2]; model: Optional[DraftModelV2]


# --- /v2 insights (`dashboard/schemas_insights.py`) ---------------------------------------------------------------

_FINITE_WIRE: ConfigDict = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)  # also `schemas_history.py`'s


def _load_part(stem: str) -> Any:
    """The sibling ``<stem>.py`` schema part, loaded by path under this module's own (checkout-unique) name."""
    path = Path(__file__).with_name(f"{stem}.py")
    spec = importlib.util.spec_from_file_location(f"{__name__}__{stem}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_insights = _load_part("schemas_insights")
InsightsPassTally, InsightsEscapes, InsightsRetries = _insights.InsightsPassTally, _insights.InsightsEscapes, _insights.InsightsRetries
InsightsBucket, InsightsTile, InsightsPhaseDuration = _insights.InsightsBucket, _insights.InsightsTile, _insights.InsightsPhaseDuration
InsightsResponse, InsightsPerformancePoint = _insights.InsightsResponse, _insights.InsightsPerformancePoint
InsightsPerformanceSeries, InsightsPerformance = _insights.InsightsPerformanceSeries, _insights.InsightsPerformance
InsightsPerformanceResponse, InsightsDetailGroup = _insights.InsightsPerformanceResponse, _insights.InsightsDetailGroup
InsightsDetailContributor, InsightsDetailResponse = _insights.InsightsDetailContributor, _insights.InsightsDetailResponse
InsightsCallDistribution, InsightsHookTiming, InsightsContributorResponse = _insights.InsightsCallDistribution, _insights.InsightsHookTiming, _insights.InsightsContributorResponse


# --- /v2 workstreams ------------------------------------------------------------------------------------------

WorkstreamStatusV2 = Literal["needs_you", "attention", "in_progress", "waiting", "done"]
UnitStateV2 = Literal["queued", "running", "gate_wait", "attention", "needs_input", "human", "done", "countersigned",
                      "merged"]
StageStatusV2 = Literal["pending", "running", "pass", "fail", "warn", "skipped", "needs_input"]
ToneV2 = Literal["ok", "bad", "warn", "info", "muted"]
UnitStageV2 = Literal["build", "mechanical_verification", "ai_verification", "merge_gate"]
MergeStateV2 = Literal["not_started", "checking", "held", "ready", "merged"]
UnitActivityV2 = Literal["needs_you", "attention", "running", "waiting", "queued", "merged", "closed"]
UnitBadgeV2 = Literal["Queued", "Building", "Verifying", "Rejected", "Inconclusive", "Blocked", "Needs reply",
                      "Ready to publish", "Checking", "Held", "Ready to merge", "Merged", "Closed", "Assessing", "Amending"]
_UNIT_STAGES = ("build", "mechanical_verification", "ai_verification", "merge_gate")
WORKSTREAM_NEEDS_MAX: Final = 3
_STATUS_TONE = {"needs_you": "warn", "attention": "bad", "in_progress": "info", "waiting": "muted", "done": "ok"}
if TYPE_CHECKING:
    from dashboard.schemas_history import (CardV2, CrashStopV2, DisplayStatusV2, EarlierRunV2, StageHintV2, _check_stage_hints, InterventionAnswerV2, MechanicalRoundV2, MechanicalRunV2, RejectionChoiceV2,
                                           RejectionDecisionResponse, RetryAssessmentV2, RetryDecisionResponseV2, RunCountsV2, WorkerAnswerRequest, WorkerAnswerResponse,
                                           RetryDecisionV2, RetryInventoryItemV2, RetryLimitDetailV2, RetryLimitV2, RetryOutcomeV2 as RetryOutcomeV2, RetrySummaryV2, RoundV2, _ensure as _ensure)
with open(__file__.removesuffix("schemas.py") + "schemas_history.py", encoding="utf-8") as _history: exec(compile(_history.read(), _history.name, "exec"))  # by path, like this file: its models are this module's
if TYPE_CHECKING:
    from dashboard.schemas_dependencies import DependencyNodeV2, DependencyPlanV2, QueueParentV2 as QueueParentV2, QueueReasonV2, _check_dependencies
with open(__file__.removesuffix("schemas.py") + "schemas_dependencies.py", encoding="utf-8") as _deps: exec(compile(_deps.read(), _deps.name, "exec"))  # the same way
if TYPE_CHECKING:
    from dashboard.schemas_resources import ResourceConfirmRequest, ResourceHolderV2, ResourceLimitV2, ResourcePoolV2, ResourcePreviewRequest, ResourceReplacementResponse, ResourcesResponse, ResourceWaiterV2
with open(__file__.removesuffix("schemas.py") + "schemas_resources.py", encoding="utf-8") as _resources: exec(compile(_resources.read(), _resources.name, "exec"))  # the same way
if TYPE_CHECKING:
    from dashboard.schemas_sidebar import DecisionReceiptV2, DecisionTargetV2, DesignReviewV2, InboxSidebarV2, RetryFixV2, RetryOptionV2, RetryReviewV2, SidebarQuestionV2, _check_questions, SidebarBoxV2, SidebarDiffV2, SidebarReviewersV2, SidebarReviewerV2, SidebarRoundsV2, SidebarStageV2, UnitSidebarV2
with open(__file__.removesuffix("schemas.py") + "schemas_sidebar.py", encoding="utf-8") as _sidebar: exec(compile(_sidebar.read(), _sidebar.name, "exec"))  # the same way


def _non_negative(value: Optional[int], field: str) -> None:
    if value is not None and value < 0:
        raise ValueError(f"{field} must be a non-negative integer")


class FramingV2(_Wire): define: Optional[str]; design: Optional[str]


class ChangeV2(_Wire):
    forge: Optional[str]; change_id: int | str; url: Optional[str]; head_sha: Optional[str]
    state: Literal["open", "merged", "closed", "unknown"]  # as last confirmed (stored Merge Gate state or landing)
    merged_ms: Optional[int]  # the recorded landing (its governing merged `land_change` row) of a merged Change


STATUS_LINE_MAX: Final = 80


class UnitNeedRefV2(_Wire):
    """A needs-you `GET /v2/inbox` item a unit or a workstream's framing links to: ``item_id`` is that item's ``id``."""

    item_id: str; kind: InboxKindV2

    _text = field_validator("item_id")(staticmethod(_non_blank_text))


class FramingActiveV2(_Wire):
    """The running Define or Design card of a workstream (live seconds = ``active_seconds + (now - anchor) / 1000``)."""

    phase: Literal["define", "design"]
    label: str
    vendor: Optional[str]
    model_short: Optional[str]
    active_seconds: Optional[int] = Field(ge=0)  # null: no recorded current attempt (no clock, never a zero)
    anchor_epoch_ms: Optional[int]


class FramingLatestV2(_Wire):
    """The card a framing step speaks for (`FramingStepV2.latest`); live seconds = ``active_seconds + (now - anchor) / 1000``."""

    card_id: str
    title: str
    status: str
    vendor: Optional[str]
    model_short: Optional[str]
    active_seconds: Optional[int] = Field(ge=0)  # null: no recorded current attempt (no clock, never a zero)
    anchor_epoch_ms: Optional[int]; display_status: Optional[DisplayStatusV2] = None


class FramingStepV2(_Wire):
    """The Define or Design stage of a workstream: ``latest`` is its newest card, or while it is
    ``awaiting`` the newest card awaiting approval (live seconds as `CardV2`), and ``need`` its first needs-you inbox
    item; ``needs_input`` is a newest card blocked on a question to the owner."""

    phase: Literal["define", "design"]
    label: str
    status: Literal["pending", "running", "pass", "warn", "fail", "skipped", "awaiting", "needs_input"]
    card_count: int = Field(ge=0)
    latest: Optional[FramingLatestV2]
    wall_seconds: Optional[int] = Field(ge=0)
    started_ms: Optional[int]
    ended_ms: Optional[int]
    need: Optional[UnitNeedRefV2]
    arena_count: int = Field(ge=0)


def _check_focus(scope: str, marks: list[Optional[bool]]) -> None:
    """``in_session`` marks: all ``null`` (no ``focus_session``; always in ``session`` scope) or all set."""
    if (scope == "session" or None in marks) and any(m is not None for m in marks):
        raise ValueError("in_session is set on every row with focus_session (scope=global only), else null")


def _check_unit_line(status_line: str, active_seconds: Optional[int], live_anchors_ms: list[int]) -> None:
    _non_blank(status_line, "status_line")
    if len(status_line) > STATUS_LINE_MAX:
        raise ValueError(f"status_line must be at most {STATUS_LINE_MAX} characters")
    _non_negative(active_seconds, "active_seconds")
    if live_anchors_ms != sorted(live_anchors_ms) or (active_seconds is None and live_anchors_ms):
        raise ValueError("live_anchors_ms must ascend, and be empty while active_seconds is null (no clock)")


class CiFreshnessV2(_Wire):
    """When a refreshable remote Unit's CI was last observed and next eligible (UTC epoch ms), at the read: ``fresh``,
    ``expired`` (age only), ``unavailable`` (a failed forge read), ``outdated`` (another HEAD or before the Build) or
    ``missing``. ``last_ok_ms``: the last successful observation, never a failed attempt. Display only."""

    state: Literal["fresh", "expired", "unavailable", "outdated", "missing"]
    last_ok_ms: Optional[int] = Field(ge=0); refresh_at_ms: int = Field(ge=0)


class _UnitFieldsV2(_Wire):
    """The leading fields a unit summary row and a unit detail share, in wire order (merged iff the Change merged)."""

    key: str
    title: str
    state: UnitStateV2
    spine: list[StageStatusV2] = Field(min_length=len(_UNIT_STAGES), max_length=len(_UNIT_STAGES))  # Build .. Merge Gate
    badge: UnitBadgeV2
    tone: Optional[ToneV2]
    change: Optional[ChangeV2]
    featured_stage: UnitStageV2
    merge_state: MergeStateV2
    activity: UnitActivityV2; retry_summary: Optional[RetrySummaryV2] = None  # summary and detail alike; absent from an older backend
    queue_reason: Optional[QueueReasonV2] = None  # a Queued Unit's served reason; absent from an older backend
    stage_hints: Optional[dict[str, StageHintV2]] = None  # by stage code, sparse; absent from an older backend
    ci_freshness: Optional[CiFreshnessV2] = None  # null: no automatic refresh target; absent from an older backend
    sidebar: Optional[UnitSidebarV2] = None  # the Desktop sidebar's facts of the current round; absent from an older backend

    @model_validator(mode="after")
    def _merge_truth(self) -> "_UnitFieldsV2":
        _check_stage_hints(self.stage_hints, self.spine)
        merged = self.change is not None and self.change.state == "merged"
        truths = {self.merge_state == "merged", self.spine[-1] == "pass", self.badge == "Merged", self.tone == "ok",
                  self.activity == "merged"}
        if truths != {merged} or (self.change is not None and self.change.merged_ms is not None and not merged):
            raise ValueError("merge_state / activity merged, spine[3] pass, badge Merged and tone ok iff the Change "
                             "merged; merged_ms only on a merged Change")
        return self


class UnitSummaryV2(_UnitFieldsV2):
    """A workstream summary's unit row: ``spine`` = its 4 stage statuses (Build .. Merge Gate); the rest as detail."""

    status_line: str  # the served phase sentence (non-blank, <= 80 chars)
    active_seconds: Optional[int]  # the detail's timers: live = active_seconds + sum((now - a) / 1000); null: no clock
    live_anchors_ms: list[int]
    need: Optional[UnitNeedRefV2]  # the unit's first needs-you inbox item
    retry_limit: Optional[RetryLimitV2] = None  # null under the limit without a decision, merged or closed

    @model_validator(mode="after")
    def _line(self) -> "UnitSummaryV2":
        _check_unit_line(self.status_line, self.active_seconds, self.live_anchors_ms)
        return self


def _check_workstream(status: str, tone: str, counts: tuple[Optional[int], ...], reason: Optional[str],
                      paused: Optional[bool] = None, label: str = "") -> None:
    if paused and (label, tone, reason) != ("Paused", "muted", None):
        raise ValueError("a paused workstream's status label is Paused, its tone muted, with no status_reason")
    if not paused and _STATUS_TONE[status] != tone:
        raise ValueError("tone must be the status tone")
    if reason is not None and (status != "waiting" or not reason.strip() or any(ord(ch) < 32 for ch in reason)):
        raise ValueError("status_reason must be one line of text, set only on a waiting workstream")
    for value in counts:
        _non_negative(value, "counts and timestamps")


class _WorkstreamFieldsV2(_Wire):
    """The summary fields a `GET /v2/workstreams` item and `GET /v2/workstreams/{workstream}` share, in wire order."""

    workstream: str
    title: str
    repo: Optional[str]
    mode: Optional[str]
    status: WorkstreamStatusV2
    status_label: str
    status_reason: Optional[str] = Field(max_length=80)  # why a ``waiting`` workstream waits (``Between units``)
    tone: ToneV2
    framing: FramingV2
    planned_units: Optional[int]
    done_units: int
    running_count: int
    needs_you_count: int
    active: bool  # not closed and at least one live (running / ready / todo / blocked / triage) card
    audit_count: int = Field(ge=0)  # this workstream's open audit findings (never counted in needs_you_count)
    latest_activity_ms: Optional[int]
    created_ms: Optional[int]
    version: str
    human_decision_count: Optional[int] = Field(ge=0)  # unsuperseded `GET /v2/trail?preset=human` rows of the ws
    framing_steps: list[FramingStepV2]  # exactly Define, then Design
    paused: Optional[bool]  # null: the pause state cannot be established (offer neither Pause nor Resume)
    dependency_plan: Optional[DependencyPlanV2] = None  # null: no usable Task DAG or ambiguous matching; absent: older backend
    finished: Optional[bool] = None  # in the Work index's Finished group by this same read; absent: older backend

    @model_validator(mode="after")
    def _workstream_consistent(self) -> "_WorkstreamFieldsV2":
        _check_workstream(self.status, self.tone, (self.planned_units, self.done_units, self.running_count,
                          self.needs_you_count, self.latest_activity_ms, self.created_ms), self.status_reason,
                          self.paused, self.status_label)
        _non_blank(self.title, "title")
        if [s.phase for s in self.framing_steps] != ["define", "design"]:
            raise ValueError("framing_steps must be the define and design steps, in order")
        _check_dependencies(self.dependency_plan, getattr(self, "units", []))  # summary or detail units
        return self


class WorkstreamNeedV2(_Wire):
    """One needs-you gate of a workstream summary; ``item_id`` is the ``id`` of the same `GET /v2/inbox` item."""

    item_id: str
    kind: InboxKindV2
    title: str
    unit_key: Optional[str]

    _text = field_validator("item_id", "title")(staticmethod(_non_blank_text))


class WorkstreamSummaryV2(_WorkstreamFieldsV2):
    """`GET /v2/workstreams` item: a workstream summary (no cards, no rounds)."""

    needs: list[WorkstreamNeedV2]  # the first min(needs_you_count, 3) needs-you inbox items, in inbox order
    framing_need: Optional[UnitNeedRefV2]  # the first needs-you inbox item outside every unit
    framing_active: Optional[FramingActiveV2]
    in_session: Optional[bool]  # with `focus_session` only: the workstream is in that chat session's scope
    units: list[UnitSummaryV2]

    @model_validator(mode="after")
    def _consistent(self) -> "WorkstreamSummaryV2":
        if len(self.needs) != min(self.needs_you_count, WORKSTREAM_NEEDS_MAX):
            raise ValueError(f"needs holds the first min(needs_you_count, {WORKSTREAM_NEEDS_MAX}) needs-you items")
        return self


class WorkstreamListResponse(_Wire):
    """`GET /v2/workstreams`: one keyset page, newest first by creation time."""

    scope: Literal["global", "session"]
    workstreams: list[WorkstreamSummaryV2]
    next_cursor: Optional[str]
    has_more: bool
    total_count: int
    counts: dict[str, int]

    @model_validator(mode="after")
    def _paged(self) -> "WorkstreamListResponse":
        if sorted(self.counts) != sorted(_STATUS_TONE) or any(v < 0 for v in self.counts.values()):
            raise ValueError("counts must hold one non-negative count per workstream status")
        if self.has_more != (self.next_cursor is not None) or self.total_count < len(self.workstreams):
            raise ValueError("next_cursor is set iff has_more, and total_count covers the page")
        _check_focus(self.scope, [w.in_session for w in self.workstreams])
        return self


class StageV2(_Wire):
    stage: UnitStageV2; label: str; status: StageStatusV2; started_ms: Optional[int]; ended_ms: Optional[int]

    @model_validator(mode="after")
    def _ordered(self) -> "StageV2":
        if self.started_ms is not None and self.ended_ms is not None and self.ended_ms < self.started_ms:
            raise ValueError("ended_ms must not precede started_ms")
        return self


class CheckV2(_Wire):
    group: str; name: str; state: StageStatusV2
    url: Optional[str]  # a forge-reported https: link (CI rows only)
    repro_command: Optional[str]
    duration_seconds: Optional[float] = Field(ge=0)

    @field_validator("url")
    @classmethod
    def _https(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and (not value.startswith("https://") or any(ch.isspace() for ch in value)):
            raise ValueError("url must be an https: link")
        return value


class MergeGateCellV2(_Wire): key: str; label: str; state: ToneV2; value: Optional[str]  # the cell's word ("Approved", ...)
class MergeGateV2(_Wire):
    state: StageStatusV2; method: Optional[str]; head_sha: Optional[str]; cells: list[MergeGateCellV2]
    snapshot_ms: Optional[int]; stale: bool
    ready_to_land: Optional[bool] = None  # merged, or exactly the land precondition (a green state is evidence only)
    observed_head_sha: Optional[str] = None  # an open snapshot's own HEAD (vs the Unit's head_sha); absent: older backend


class PanelLaneV2(_Wire): card_id: str; phase: Optional[str]; status: str; verdict: Optional[str]; vendor: Optional[str]; model_short: Optional[str]; display_status: Optional[DisplayStatusV2] = None


class PanelV2(_Wire):
    id: str; consensus: str; has_disagreement: bool; dissent_lead: Optional[str]; lanes: list[PanelLaneV2]
    expected_lanes: Optional[int] = Field(default=None, ge=0)  # max(spawned, served lanes); absent: older backend
    decided_lanes: Optional[int] = Field(default=None, ge=0)  # lanes consensus counts

    @model_validator(mode="after")
    def _counts(self) -> "PanelV2":
        if (self.expected_lanes is None) != (self.decided_lanes is None) or self.expected_lanes is not None and (
                len(self.lanes) > self.expected_lanes or (self.decided_lanes or 0) > self.expected_lanes):
            raise ValueError("decided_lanes <= expected_lanes >= the served lanes, served together")
        return self


class CountersignV2(_Wire): id: str; panel_id: Optional[str]
# A Unit's specialist review (#471): server-decided states, labels, tones and `ActionV2` pins; open enums for clients.
class SpecialistReviewerV2(_Wire):
    id: str; name: str; role: str; state: str; label: str; tone: ToneV2; verdict: Optional[str]; reason: Optional[str]; findings: list[str]
    model: Optional[SpecialistResolvedModelV2]; card_id: Optional[str]; head_sha: Optional[str]; brief_sha256: Optional[str]; action: Optional[str]
    # Absent from an older backend. The flat fields above are the controlling attempt's; a current reviewer has an action or a reason, an earlier round neither.
    controlling_attempt: Optional[int] = Field(default=None, ge=1); attempts: list[SpecialistAttemptV2] = Field(default_factory=list)  # oldest first
    rerun_action: Optional[ActionV2] = None; rerun_disabled_reason: Optional[str] = None
class SpecialistRoundV2(_Wire):
    id: str; index: Optional[int]; ts: Optional[str]; head_sha: Optional[str]; base_branch: Optional[str]; policy_revision: Optional[str]
    pr_number: Optional[int]; branch: Optional[str]; workstream: Optional[str]; rostered: bool
    unit: Optional[str] = None; diff_base_sha: Optional[str] = None; mechanical_verify_decision_id: Optional[str] = None  # null: not recorded
class SpecialistHistoryV2(SpecialistRoundV2): reviewers: list[SpecialistReviewerV2]  # the round's results as reviewed
class SpecialistReviewV2(_Wire):
    state: str; label: str; tone: ToneV2; reason: str; policy_revision: Optional[str]; head_sha: Optional[str]; base_branch: Optional[str]
    round: Optional[SpecialistRoundV2]; countersignable: bool; failing_reviewer_ids: list[str]; countersign_id: Optional[str]
    reviewers: list[SpecialistReviewerV2]; history: list[SpecialistHistoryV2]; actions: list[ActionV2]
class RetryV2(_Wire): round: int = Field(ge=1); max_rounds: Optional[int] = Field(ge=1)  # a queued or running Build retry (null max: unconfigured)


class UnitDetailV2(_UnitFieldsV2):
    """One delivery unit of `GET /v2/workstreams/{workstream}` (unclipped: every round and card). Timers are
    integer seconds; ``live_anchors_ms`` holds the open-run start of every running card (parallel lanes each count),
    so live active seconds = ``active_seconds + sum((now - a) / 1000)``; ``anchor_epoch_ms`` is the earliest.
    Timers and Build / AI spans cover only the newest round's current attempts (null seconds: one lacks evidence)."""

    fast_path: bool  # the governing receipt earned the Mechanical Checks-only fast path (display only)
    retry: Optional[RetryV2]; stage_flow: list[StageV2]; checks: list[CheckV2]; merge_gate: Optional[MergeGateV2]
    rounds: list[RoundV2]; panel: Optional[PanelV2]; countersign: Optional[CountersignV2]; actions: list[ActionV2]
    active_seconds: Optional[int]; wall_seconds: int = Field(ge=0); anchor_epoch_ms: Optional[int]; live_anchors_ms: list[int]
    status_line: str  # the served phase sentence (non-blank, <= 80 chars), the unit summary's own
    need: Optional[UnitNeedRefV2]  # the unit's first needs-you inbox item
    specialist_review: Optional[SpecialistReviewV2] = None  # null when nothing applies; absent from an older backend
    retry_limit: Optional[RetryLimitDetailV2] = None  # the Retry-limit step; absent from an older backend
    retry_review: Optional[RetryReviewV2] = None  # the open Retry choices on exact terms; null: none, or not provable
    decision_receipts: Optional[list[DecisionReceiptV2]] = None  # the stored decisions; null: not readable

    @model_validator(mode="after")
    def _consistent(self) -> "UnitDetailV2":
        if [(s.stage, s.status) for s in self.stage_flow] != list(zip(_UNIT_STAGES, self.spine, strict=True)):
            raise ValueError("stage_flow must be the 4 unit stages in order and spine their statuses")
        if self.anchor_epoch_ms != (self.live_anchors_ms[0] if self.live_anchors_ms else None):
            raise ValueError("anchor_epoch_ms must be the first live_anchors_ms entry (else null)")
        if self.merge_gate is not None and (self.merge_gate.state == "pass") != (self.merge_state == "merged"):
            raise ValueError("merge_gate.state is pass exactly when merge_state is merged")
        _check_unit_line(self.status_line, self.active_seconds, self.live_anchors_ms)  # ascending anchors, seconds >= 0
        return self


class ArenaV2(_Wire): arena_id: str; title: Optional[str]; status: str; target: str; created_ms: Optional[int]; candidate_count: int


class PauseRunningV2(_Wire): card_id: str; phase: str; title: str; branch: Optional[str]; head_sha: Optional[str]
class PauseForgeOperationV2(_Wire): card_id: Optional[str]; kind: str; url: Optional[str]; head_sha: Optional[str]


class WorkstreamPauseV2(_Wire):
    """The served pause summary of a paused workstream (`review_href`: the Desktop route of its full review, its
    Workstream-filtered Ledger)."""

    decision_id: str; paused_at_ms: int = Field(ge=0); actor: Optional[str]; why: Optional[str]
    running: list[PauseRunningV2]; held: list[str]
    pending_decisions: Optional[int] = Field(ge=0)  # null: the count cannot be read now
    forge_operations: list[PauseForgeOperationV2]; review_href: str


if TYPE_CHECKING:
    from dashboard.schemas_work import WorkActiveResponse, WorkAllResponse, WorkGroupV2, WorkItemRefV2, WorkOutsideV2, WorkPlannedV2, WorkProgressV2, WorkRowV2, WorkUnitRefV2, WorkViewV2, WorkWeekV2, _check_work_view
with open(__file__.removesuffix("schemas.py") + "schemas_work.py", encoding="utf-8") as _work: exec(compile(_work.read(), _work.name, "exec"))  # by path, like schemas_history.py


class WorkstreamDetailResponse(_WorkstreamFieldsV2):
    """`GET /v2/workstreams/{workstream}`: the list summary fields plus unit detail, arenas and design actions."""

    units: list[UnitDetailV2]; arenas: list[ArenaV2]
    framing_cards: list[CardV2]  # every Define / Design card outside every unit, oldest first
    actions: list[ActionV2]
    pause: Optional[WorkstreamPauseV2]  # null unless paused is true
    design_receipts: Optional[list[DecisionReceiptV2]] = None  # per decided Design Card; null: not readable
    work_view: Optional[WorkViewV2] = None  # what the Work detail lists, in order; absent: older backend

    @model_validator(mode="after")
    def _pause_iff_paused(self) -> "WorkstreamDetailResponse":
        if (self.pause is not None) != (self.paused is True):
            raise ValueError("pause is set exactly when paused is true")
        _check_work_view(self.work_view, [u.key for u in self.units], self.dependency_plan)
        return self


class PauseResponse(_Wire):
    """`POST /workstreams/{workstream}/pause`; a repeat is ``already_paused`` with the same ``decision_id``."""

    ok: bool; workstream: str; paused: bool; already_paused: bool; decision_id: str
    running: list[PauseRunningV2]; held: list[str]; pending_decisions: Optional[int] = Field(ge=0)
    forge_operations: list[PauseForgeOperationV2]


class ResumeInvalidatedV2(_Wire): card_id: str; reason: str
class ResumeStartedV2(_Wire): card_id: str; phase: str


class ResumeResponse(_Wire):
    """`POST /workstreams/{workstream}/resume` result, also the body of its `409` ``resume_incomplete`` refusal."""

    ok: bool; workstream: str; paused: Optional[bool]; already_resumed: bool; resume_incomplete: bool
    decision_id: Optional[str]; released: list[str]; invalidated: list[ResumeInvalidatedV2]
    started: list[ResumeStartedV2]; unblocked: list[str]; incomplete: list[str]
    pending_decisions: Optional[int] = Field(ge=0); next_steps: list[str]
    warnings: list[str]  # reads that failed after the hold completed; a successful resume can carry some


# `InboxItemV2.intervention` (text served whole; open enums: an unknown ``type`` renders as a ``message``).
class InterventionOptionV2(_Wire): id: str; label: str; consequence: str; recommended: bool
class InterventionRecommendationV2(_Wire): option_id: Optional[str]; why: str
class InterventionConditionV2(_Wire): code: str; reported_ms: Optional[int]; check: str; checked_ms: Optional[int]; repo: Optional[str]; facts: list[str]; facts_withheld: int = Field(default=0, ge=0)
class InterventionParkedV2(_Wire): code: str; recurrences: int = Field(ge=0); limit: Optional[int] = Field(ge=0)
class InterventionResponseV2(_Wire): id: str; label: str; effect: str; draft: str = Field(min_length=1); generic: bool = False  # never sent; generic: the one card-naming draft

class InterventionV2(_Wire):
    type: str; provenance: str; unavailable_reason: Optional[str]; headline: Optional[str]; why: Optional[str]
    who_can_act: str; options: list[InterventionOptionV2]; recommendation: Optional[InterventionRecommendationV2]
    condition: Optional[InterventionConditionV2]; parked: Optional[InterventionParkedV2]
    replies_since: int = Field(ge=0); message_clipped: bool; responses: list[InterventionResponseV2]; request_key: Optional[str] = None; goal: Optional[str] = None; answer: Optional[InterventionAnswerV2] = None  # request_key: opaque, one per request

    _text = field_validator("type", "provenance", "who_can_act")(staticmethod(_non_blank_text))

    @model_validator(mode="after")
    def _consistent(self) -> "InterventionV2":
        ids, rec = [o.id for o in self.options], self.recommendation
        if (self.provenance == "unavailable") != (self.unavailable_reason is not None) or len(ids) != len(set(ids)) \
                or sum(o.recommended for o in self.options) > 1 or len({r.id for r in self.responses}) != len(self.responses) \
                or (rec is not None and rec.option_id is not None and rec.option_id not in ids and ids) or sum(r.generic for r in self.responses) > 1:
            raise ValueError("unavailable_reason iff unavailable; unique option and response ids; one recommended option; one generic response at most")
        return self

# `GET /v2/inbox/{item_id}` detail parts and the `POST /v2/inbox/{item_id}/recheck` result.
class InterventionMessageV2(_Wire): text: str; truncated: bool; withheld_lines: int = Field(ge=0); author: Optional[str]; created_ms: Optional[int]
class InterventionAttemptV2(_Wire): what: str; result: str
class InterventionEvidenceV2(_Wire): label: str; detail: str
class InterventionRunV2(_Wire): index: int; outcome: Optional[str]; started_ms: Optional[int]; ended_ms: Optional[int]; summary: Optional[str]
class InterventionCommentV2(_Wire): author: Optional[str]; created_ms: Optional[int]; text: str; truncated: bool; by_worker: bool
class InterventionClosedV2(_Wire): at_ms: Optional[int]; how: str
class InterventionPriorDecisionV2(_Wire): id: str; label: str; why: Optional[str]; result: Optional[str]; ts_ms: Optional[int]
class InterventionPriorV2(_Wire):  # ``decisions``: newest first, a page of at most 20; ``decisions_next`` pages older
    asked_ms: Optional[int]; type: str; headline: Optional[str]; message: Optional[str]; closed: Optional[InterventionClosedV2]
    replies: list[InterventionCommentV2] = Field(max_length=50); replies_total: int = Field(ge=0)  # oldest first
    decisions: list[InterventionPriorDecisionV2] = Field(max_length=20); decisions_total: int = Field(ge=0); decisions_next: Optional[str]
class InterventionMetaV2(_Wire): card_id: Optional[str]; run_id: Optional[int]; request_id: Optional[str]; workstream: Optional[str]; unit_key: Optional[str]; repo: Optional[str]
class InterventionRecheckResponse(_Wire): ok: bool; check: str; checked_ms: Optional[int]; throttled: bool


class InboxItemV2(_Wire):
    """One `GET /v2/inbox` item: something that needs (or soon needs) the owner, with its server-decided actions."""

    id: str
    kind: InboxKindV2
    needs_you: bool  # exactly ``lane == "needs_you"``
    lane: InboxLaneV2  # derived from ``needs_you`` when absent (an older item: ``needs_you`` or ``handled``)
    lane_reason: Optional[str] = None  # why an item does not need you, else null
    title: str
    sentence: str
    context: Optional[str]
    workstream: Optional[str]
    unit_key: Optional[str]
    repo: Optional[str]
    card_id: Optional[str]
    created_ms: Optional[int]
    deep_link: str  # relative to /api/plugins/factonio
    actions: list[ActionV2]
    in_session: Optional[bool]  # with `focus_session` only: the item is in that chat session's inbox
    intervention: Optional[InterventionV2] = None  # absent from an older backend
    reason: Optional[str] = None  # needs-you lane only: one line (<= 80 chars) from structured facts, never worker text
    rejection_choice: Optional[RejectionChoiceV2] = None  # a current rejection's open owner choice, confirmed on the Dashboard

    _text = field_validator("id", "title", "sentence")(staticmethod(_non_blank_text))
    _relative_link = field_validator("deep_link")(staticmethod(_check_endpoint))

    @model_validator(mode="after")
    def _reason_line(self) -> "InboxItemV2":
        rec, iv = (self.intervention.recommendation, self.intervention) if self.intervention else (None, None)
        if iv is not None and rec is not None and rec.option_id is not None and not iv.options and not (
                self.kind == "retry_limit_decision" and any(a.kind == "record_retry_decision" and a.pins.get("choice")
                                                            == rec.option_id for a in self.actions)):
            raise ValueError("a recommendation outside the options is only a Retry-limit decision's served choice")
        if self.reason is not None:
            _non_blank(self.reason, "reason")
            if self.lane != "needs_you" or len(self.reason) > STATUS_LINE_MAX:
                raise ValueError(f"reason is a needs-you item's line of at most {STATUS_LINE_MAX} chars, else null")
        return self

    @model_validator(mode="before")
    @classmethod
    def _lane(cls, data: Any) -> Any:
        if isinstance(data, dict) and isinstance(data.get("needs_you"), bool):
            data = {"lane": "needs_you" if data["needs_you"] else "handled", **data}
            if data["needs_you"] != (data["lane"] == "needs_you"):
                raise ValueError('needs_you must equal lane == "needs_you"')
        return data


class InboxResponse(_Wire):
    """`GET /v2/inbox`: every attention item in scope (needs-you first) and its summary."""

    scope: Literal["global", "session"]; summary: AttentionSummaryV2; items: list[InboxItemV2]; version: str; sidebar: Optional[InboxSidebarV2] = None

    @model_validator(mode="after")
    def _summary_matches_items(self) -> "InboxResponse":
        needs = [i for i in self.items if i.needs_you]
        if self.summary.need_you_count != len(needs):
            raise ValueError("summary.need_you_count must equal the number of needs-you items")
        if self.summary.maintenance_count != sum(1 for i in self.items if i.lane == "maintenance"):
            raise ValueError("summary.maintenance_count must equal the number of maintenance items")
        first = [(i.kind, i.title) for i in needs[:INBOX_PREVIEW_MAX]]
        if [(p.kind, p.title) for p in self.summary.preview] != first:
            raise ValueError("summary.preview must list the first needs-you items in order")
        if (self.scope == "session") != (self.summary.outside_need_you_count is not None):
            raise ValueError("summary.outside_need_you_count is set in session scope only")
        _check_focus(self.scope, [i.in_session for i in self.items])
        _check_questions(self.sidebar, [i.id for i in needs], self.scope == "session")
        return self


class InterventionDetailResponse(_Wire):
    """`GET /v2/inbox/{item_id}`: the item, its full worker message, attempts, evidence, runs, the current block's
    comments (oldest 50 of ``comments_total``), every run and a page of earlier blocks (newest 20 of ``prior_total``)."""

    item: InboxItemV2; message: Optional[InterventionMessageV2]; attempts: list[InterventionAttemptV2]
    evidence: list[InterventionEvidenceV2]; runs: list[InterventionRunV2]; meta: InterventionMetaV2; version: str
    comments: list[InterventionCommentV2] = Field(max_length=50); comments_total: int = Field(ge=0)
    prior: list[InterventionPriorV2] = Field(max_length=20); prior_total: int = Field(ge=0); prior_next: Optional[str]; request_key: Optional[str] = None


class V2RefreshResponse(_Wire):
    """`POST /v2/refresh` (``202``): which background refreshers this request started (``false``: none was due, one
    is already running, or no ``workstream`` was given for the Merge Gate refresher)."""

    summaries_kicked: bool; gate_refresh_kicked: bool
