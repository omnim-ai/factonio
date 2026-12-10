"""Pydantic wire schemas of the dashboard API, the single source of `src/desktop/types/api.generated.ts`.

Stdlib + Pydantic only (no `factonio`, no `fastapi`): `dashboard/plugin_api.py` and `tools/generate_api_types.py`
both load this file by path. Regenerate the TypeScript after any edit: `python3 tools/generate_api_types.py`.
"""

from typing import Any, Final, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

__all__ = [
    "API_VERSION", "StatusResponse", "ActionDescriptor", "ActionInputV2", "ActionV2", "V2ErrorDetail", "V2Error",
    "TaxonomyDecisionType", "TaxonomyResult", "TaxonomyEntry", "TaxonomyPhase", "TaxonomyResponse", "ChangeEvent",
    "EventsResponse",
    "PolicyFieldV2", "ModelFieldV2", "PolicyDefaultsV2", "RepoHarnessV2", "RepoV2", "ReposResponse", "VerifyPanelMemberV2",
    "VerifyPanelV2", "WatchdogPolicyV2", "OtlpEndpointV2", "TelemetryPolicyV2", "DoctorCheckV2", "DoctorSummaryV2",
    "PolicyResponse", "LedgerItem", "LedgerFacets", "LedgerResponse", "TrailDecisionResponseV2",
    "InsightsPassTally", "InsightsEscapes", "InsightsRetries", "InsightsBucket", "InsightsTile", "InsightsPhaseDuration",
    "InsightsResponse",
    "FramingV2", "UnitNeedRefV2", "FramingActiveV2", "UnitSummaryV2", "WorkstreamNeedV2", "WorkstreamSummaryV2", "WorkstreamListResponse", "StageV2", "CheckV2",
    "MergeGateCellV2", "MergeGateV2", "ChangeV2", "CardV2", "RoundV2", "PanelLaneV2", "PanelV2", "CountersignV2",
    "RetryV2", "UnitDetailV2", "ArenaV2", "WorkstreamDetailResponse",
    "AttentionPreviewV2", "AttentionSummaryV2", "InboxItemV2", "InboxResponse", "V2RefreshResponse",
]

# Bumped only on an authorized breaking change; additive fields and capabilities keep it.
API_VERSION: Final = 1

_WIRE = ConfigDict(extra="forbid", strict=True)


def _non_blank(value: Optional[str], field: str) -> None:
    if value is None or not value.strip():
        raise ValueError(f"{field} must be a non-blank string")
    if any(ord(ch) < 32 or ord(ch) == 0x7F for ch in value):
        raise ValueError(f"{field} must not contain NUL or control characters")


InboxKindV2 = Literal["land_change", "approve_design", "approve_harness", "reply_blocked", "review_rejection",
                      "publish_change", "audit_finding"]
INBOX_PREVIEW_MAX: Final = 5


class AttentionPreviewV2(BaseModel):
    model_config = _WIRE

    kind: InboxKindV2
    title: str


class AttentionSummaryV2(BaseModel):
    """What needs the owner: the needs-you item count, live running cards, the open audit findings in scope (never
    needs-you items) and the first needs-you items."""

    model_config = _WIRE

    need_you_count: int
    running_count: int
    audit_count: int = Field(ge=0)
    preview: list[AttentionPreviewV2]
    outside_need_you_count: Optional[int] = Field(ge=0)  # session scope: global needs-you minus this session's

    @model_validator(mode="after")
    def _bounded(self) -> "AttentionSummaryV2":
        if self.need_you_count < 0 or self.running_count < 0:
            raise ValueError("need_you_count and running_count must be non-negative")
        if len(self.preview) != min(self.need_you_count, INBOX_PREVIEW_MAX):
            raise ValueError(f"preview holds the first min(need_you_count, {INBOX_PREVIEW_MAX}) needs-you items")
        return self


class StatusResponse(BaseModel):
    """`GET /status`: status pill summary plus the backend's API version and capability manifest; ``attention`` is
    the `GET /v2/inbox?scope=global` summary (``null`` while a store it reads is unreadable)."""

    model_config = _WIRE

    ok: bool
    repos_count: int
    counts: dict[str, int]
    models: dict[str, dict[str, Any]]
    cross_model_warning: Optional[str]
    api_version: int
    capabilities: list[str]
    attention: Optional[AttentionSummaryV2]

    @model_validator(mode="after")
    def _global_attention(self) -> "StatusResponse":
        if self.attention is not None and self.attention.outside_need_you_count is not None:
            raise ValueError("attention is the global summary: outside_need_you_count must be null")
        return self


class ActionDescriptor(BaseModel):
    """A server-decided action: clients render it and POST `pins` back opaquely, never re-deriving eligibility."""

    model_config = _WIRE

    kind: str  # open enum: clients ignore kinds they do not know
    label: str
    enabled: bool
    disabled_reason: Optional[str]
    endpoint: str  # relative to /api/plugins/factonio
    pins: dict[str, str | int | bool | None]

    @field_validator("kind", "label")
    @classmethod
    def _text(cls, value: str, info: ValidationInfo) -> str:
        _non_blank(value, str(info.field_name))
        return value

    @field_validator("endpoint")
    @classmethod
    def _relative_endpoint(cls, value: str) -> str:
        return _check_endpoint(value)

    @model_validator(mode="after")
    def _disabled_reason_iff_disabled(self) -> "ActionDescriptor":
        _check_disabled_reason(self.enabled, self.disabled_reason)
        return self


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


# --- /v2 ---------------------------------------------------------------------------------------------------------


class ActionInputV2(BaseModel):
    """A value the human supplies before posting an `ActionV2` (posted under ``name`` beside the pins)."""

    model_config = _WIRE

    name: str
    label: str
    type: Literal["text", "multiline"]
    required: bool
    max_length: int

    @field_validator("name", "label")
    @classmethod
    def _text(cls, value: str, info: ValidationInfo) -> str:
        _non_blank(value, str(info.field_name))
        return value

    @field_validator("max_length")
    @classmethod
    def _positive(cls, value: int) -> int:
        if value < 1:
            raise ValueError("max_length must be positive")
        return value


class ActionV2(BaseModel):
    """A server-decided `/v2` action: POST ``{**pins, **inputs, "confirmed": true}`` to ``endpoint``, plus an
    ``idempotency_key`` iff ``accepts_idempotency_key``."""

    model_config = _WIRE

    kind: str  # open enum: clients ignore kinds they do not know
    label: str
    consequence_label: str
    enabled: bool
    disabled_reason: Optional[str]
    endpoint: str  # relative to /api/plugins/factonio
    method: Literal["POST", "PATCH"]
    pins: dict[str, str | int | bool | list[str] | None]
    inputs: list[ActionInputV2]
    confirmation: Literal["none", "hold_or_sha", "confirm"]
    accepts_idempotency_key: bool

    @field_validator("kind", "label", "consequence_label")
    @classmethod
    def _text(cls, value: str, info: ValidationInfo) -> str:
        _non_blank(value, str(info.field_name))
        return value

    @field_validator("endpoint")
    @classmethod
    def _relative_endpoint(cls, value: str) -> str:
        return _check_endpoint(value)

    @model_validator(mode="after")
    def _consistent(self) -> "ActionV2":
        _check_disabled_reason(self.enabled, self.disabled_reason)
        names = [i.name for i in self.inputs]
        if len(names) != len(set(names)) or set(names) & {*self.pins, "confirmed"} or "confirmed" in self.pins:
            raise ValueError("input names must be unique and never shadow a pin or 'confirmed'")
        return self


class V2ErrorDetail(BaseModel):
    model_config = _WIRE

    code: Literal["invalid_request", "not_found", "conflict", "forbidden", "store_unavailable"]
    message: str


class V2Error(BaseModel):
    """Every `/v2` error body: ``{"detail": {"code", "message"}}`` (never FastAPI's list-shaped 422)."""

    model_config = _WIRE

    detail: V2ErrorDetail


class TaxonomyDecisionType(BaseModel):
    model_config = _WIRE

    code: str
    label: str
    category: Literal["human", "gate", "lifecycle", "verification", "audit", "system"]
    importance: Literal["routine", "key", "attention"]
    aliases: list[str]


class TaxonomyResult(BaseModel):
    model_config = _WIRE

    code: str
    label: str
    tone: Literal["ok", "bad", "warn", "info", "muted"]


class TaxonomyEntry(BaseModel):
    model_config = _WIRE

    code: str
    label: str


class TaxonomyPhase(BaseModel):
    model_config = _WIRE

    code: str
    label: str


class TaxonomyResponse(BaseModel):
    """`GET /v2/meta/taxonomy`: every label, category and tone clients render (never hardcoded client-side)."""

    model_config = _WIRE

    version: str
    decision_types: list[TaxonomyDecisionType]
    results: list[TaxonomyResult]
    categories: list[TaxonomyEntry]
    stages: list[TaxonomyEntry]
    workstream_statuses: list[TaxonomyEntry]
    inbox_kinds: list[TaxonomyEntry]
    phases: list[TaxonomyPhase]  # exactly the phases `POST /v2/trail/decisions` accepts
    card_phases: list[TaxonomyEntry]  # every card phase code (`define` .. `verify-formal`) and its label

    @model_validator(mode="after")
    def _aliases_disjoint(self) -> "TaxonomyResponse":
        codes = [t.code for t in self.decision_types]
        aliases = [a for t in self.decision_types for a in t.aliases]
        if len(set(codes)) != len(codes) or len(set(aliases)) != len(aliases) or set(codes) & set(aliases):
            raise ValueError("decision codes and aliases must be unique and disjoint")
        return self


class ChangeEvent(BaseModel):
    model_config = _WIRE

    seq: int
    entity: str  # open enum: workstream | inbox | trail | repos | policy | insights | status
    id: str  # a workstream slug, a repo slug or "*"
    version: str


class EventsResponse(BaseModel):
    """`GET /v2/events`: changes after ``since`` in strictly increasing ``seq`` order, plus the next cursor."""

    model_config = _WIRE

    cursor: str
    reset: bool
    events: list[ChangeEvent]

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


class PolicyFieldV2(BaseModel):
    """One inheritable setting: the stored ``value`` at this level, the ``inherited`` one, the ``effective`` one and
    where it comes from (precedence repo > global > default; ``invalid`` fails closed, ``ask`` for approval policies)."""

    model_config = _WIRE

    value: str | int | None
    inherited: str | int | None
    effective: str | int | None
    source: PolicySource


class ModelFieldV2(BaseModel):
    """One phase model: ``{value, inherited, effective, source}`` plus its vendor family, short model id and read-only
    reasoning effort (a level or ``None``; ``reasoning_effort_source`` ``invalid`` when the stored value is rejected)."""

    model_config = _WIRE

    value: Optional[str]
    inherited: Optional[str]
    effective: Optional[str]
    source: PolicySource
    vendor: Optional[str]
    model_short: Optional[str]
    reasoning_effort: Optional[str]
    reasoning_effort_source: PolicySource


class PolicyDefaultsV2(BaseModel):
    """Every inheritable repository setting at the global level."""

    model_config = _WIRE

    merge_policy: PolicyFieldV2
    merge_method: PolicyFieldV2
    publish_policy: PolicyFieldV2
    max_retries: PolicyFieldV2
    gate_verify_on_ci: PolicyFieldV2
    overlap_rebase_policy: PolicyFieldV2
    default_rigor: PolicyFieldV2
    design_provider: PolicyFieldV2
    design_approval: PolicyFieldV2
    o11y_check: PolicyFieldV2
    flag_audit: PolicyFieldV2

    @model_validator(mode="after")
    def _never_auto_by_fallback(self) -> "PolicyDefaultsV2":
        _check_ask_fallback(self)
        return self


def _check_ask_fallback(policy: Any) -> None:
    for name in ("merge_policy", "publish_policy", "design_approval"):
        field = getattr(policy, name)
        if field.effective not in ("ask", "auto") or (field.source == "invalid" and field.effective != "ask"):
            raise ValueError(f"{name} must resolve to ask or auto, and to ask when invalid")


class RepoHarnessV2(BaseModel):
    """`GET /v2/repos/{slug}/harness`: the live `.factonio/` command digest vs the owner-approved one (read-only)."""

    model_config = _WIRE

    present: bool
    approved: bool
    reason: Optional[str]
    live_digest: Optional[str]
    approved_digest: Optional[str]
    approved_at: Optional[str]
    approved_by: Optional[str]
    commands: list[str]
    added_commands: list[str]
    removed_commands: list[str]
    actions: list[ActionV2]

    @model_validator(mode="after")
    def _consistent(self) -> "RepoHarnessV2":
        if self.approved and (self.reason is not None or self.live_digest is None
                              or self.live_digest != self.approved_digest):
            raise ValueError("an approved harness has no reason and its live digest equals the approved digest")
        if not self.approved and not self.reason:
            raise ValueError("an unapproved harness carries its reason")
        return self


class RepoV2(BaseModel):
    """`GET /v2/repos/{slug}`: one registered repository (never its checkout path)."""

    model_config = _WIRE

    slug: str
    repo: Optional[str]
    forge: Optional[str]
    host: Optional[str]
    url: Optional[str]
    default_branch: Optional[str]
    has_required_checks: bool
    merge_policy: PolicyFieldV2
    merge_method: PolicyFieldV2
    publish_policy: PolicyFieldV2
    max_retries: PolicyFieldV2
    gate_verify_on_ci: PolicyFieldV2
    overlap_rebase_policy: PolicyFieldV2
    default_rigor: PolicyFieldV2
    design_provider: PolicyFieldV2
    design_approval: PolicyFieldV2
    o11y_check: PolicyFieldV2
    flag_audit: PolicyFieldV2
    models: dict[str, ModelFieldV2]
    harness: RepoHarnessV2

    @model_validator(mode="after")
    def _never_auto_by_fallback(self) -> "RepoV2":
        _check_ask_fallback(self)
        return self


class ReposResponse(BaseModel):
    """`GET /v2/repos`: every registered repository plus the global defaults they inherit."""

    model_config = _WIRE

    repos: list[RepoV2]
    defaults: PolicyDefaultsV2


class VerifyPanelMemberV2(BaseModel):
    model_config = _WIRE

    label: str
    vendor: Optional[str]
    model_short: Optional[str]
    reasoning_effort: Optional[str]


class VerifyPanelV2(BaseModel):
    model_config = _WIRE

    source: PolicySource
    valid: bool
    warning: Optional[str]
    advisories: list[str]
    members: list[VerifyPanelMemberV2]


class WatchdogPolicyV2(BaseModel):
    model_config = _WIRE

    interval_minutes: int
    stale_heartbeat_minutes: int
    initial_progress_minutes: int


class DoctorCheckV2(BaseModel):
    model_config = _WIRE

    name: str
    ok: bool


class DoctorSummaryV2(BaseModel):
    """Path-free Doctor summary: no ``detail`` text."""

    model_config = _WIRE

    ok: bool
    failing: list[str]
    warnings_count: int
    checks: list[DoctorCheckV2]


class OtlpEndpointV2(BaseModel):
    """The global OTLP collector: ``value`` only when valid (an invalid one is never echoed), ``effective`` its traces
    URL."""

    model_config = _WIRE

    value: Optional[str]
    effective: Optional[str]
    source: Literal["global", "default", "invalid"]


class TelemetryPolicyV2(BaseModel):
    """Trace export (OTLP), server-resolved and fail-closed: never a file path, an invalid endpoint or a header; only
    the number of auth headers the env configures."""

    model_config = _WIRE

    otlp_export: PolicyFieldV2
    otlp_endpoint: OtlpEndpointV2
    file_sink: Literal["default", "custom", "invalid"]
    sinks: list[Literal["file", "http"]]
    auth_header_env: list[str]
    auth_headers_configured: int
    warnings: list[str]


class PolicyResponse(BaseModel):
    """`GET /v2/policy`: global defaults, phase models, Verification Panel, precedence, watchdog, trace export and
    Doctor."""

    model_config = _WIRE

    defaults: PolicyDefaultsV2
    phase_models: dict[str, ModelFieldV2]
    verify_panel: VerifyPanelV2
    precedence: list[str]
    watchdog: WatchdogPolicyV2
    telemetry: TelemetryPolicyV2
    doctor: DoctorSummaryV2


class LedgerItem(BaseModel):
    """One `trail.db` decision as the `/v2` ledger renders it: taxonomy-classified, flagged, host paths removed."""

    model_config = _WIRE

    id: str
    ts: str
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

    @model_validator(mode="after")
    def _consistent(self) -> "LedgerItem":
        if self.is_superseded != bool(self.superseded_by) or self.flagged != bool(self.flag_kinds):
            raise ValueError("is_superseded / flagged must agree with superseded_by / flag_kinds")
        return self


class LedgerFacets(BaseModel):
    """Counts over the whole filtered ledger (one read snapshot); rows without a repository are not in ``by_repo``."""

    model_config = _WIRE

    by_category: dict[str, int]
    by_repo: dict[str, int]
    by_result_tone: dict[str, int]
    by_actor_kind: dict[str, int]


class LedgerResponse(BaseModel):
    """`GET /v2/trail`: a newest-first keyset page; follow ``next_cursor`` (as ``before``) while ``has_more``."""

    model_config = _WIRE

    items: list[LedgerItem]
    next_cursor: Optional[str]
    has_more: bool
    total_count: int
    facets: LedgerFacets

    @model_validator(mode="after")
    def _cursor_iff_more(self) -> "LedgerResponse":
        if self.has_more != (self.next_cursor is not None) or self.total_count < len(self.items):
            raise ValueError("next_cursor is set iff has_more, and total_count covers the page")
        return self


class TrailDecisionResponseV2(BaseModel):
    """`POST /v2/trail/decisions`: the recorded row (``201``), or the stored row of a replayed idempotency key."""

    model_config = _WIRE

    ok: bool
    decision: LedgerItem
    replayed: bool


# --- /v2 insights -----------------------------------------------------------------------------------------------

_FINITE_WIRE = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class InsightsPassTally(BaseModel):
    """Verdicts in one bucket: ``pass`` of ``total`` (pass + reject + inconclusive)."""

    model_config = _WIRE
    # `pass` is a Python keyword, so the wire field names are declared through `__annotations__` (no alias).
    __annotations__ = {"pass": int, "total": int}


class InsightsEscapes(BaseModel):
    model_config = _WIRE

    escaped: int
    verified: int


class InsightsRetries(BaseModel):
    model_config = _WIRE

    retries: int
    units: int


class InsightsBucket(BaseModel):
    model_config = _WIRE

    start_ms: int
    end_ms: int
    code_check: InsightsPassTally
    behavior_check: InsightsPassTally
    escapes: InsightsEscapes
    retries: InsightsRetries
    workstreams_started: int


class InsightsTile(BaseModel):
    """A KPI folded from the bucket series: ``value = numerator / denominator`` (null when it is 0)."""

    model_config = _FINITE_WIRE

    key: str  # open enum: code_check_pass_rate | behavior_check_pass_rate | escape_rate | avg_retries | workstreams_count
    label: str
    value: Optional[float]
    previous: Optional[float]
    delta: Optional[float]
    numerator: int
    denominator: int


class InsightsPhaseDuration(BaseModel):
    model_config = _FINITE_WIRE

    phase: str
    label: str
    median_seconds: Optional[float]
    p90_seconds: Optional[float]
    count: int


class InsightsResponse(BaseModel):
    """`GET /v2/insights`: contiguous equal-width buckets (oldest first), tiles folded from them, phase durations."""

    model_config = _WIRE

    range: Literal["7d", "30d", "all"]
    repo: Optional[str]
    buckets: list[InsightsBucket]
    tiles: list[InsightsTile]
    phase_durations: list[InsightsPhaseDuration]
    generated_ms: int

    @model_validator(mode="after")
    def _contiguous(self) -> "InsightsResponse":
        spans = [(b.start_ms, b.end_ms) for b in self.buckets]
        widths = {end - start for start, end in spans}
        if not spans or len(widths) != 1 or min(widths) <= 0:
            raise ValueError("buckets must be non-empty and of one positive width")
        if any(b[0] != a[1] for a, b in zip(spans, spans[1:], strict=False)):
            raise ValueError("buckets must be contiguous, oldest first")
        return self


# --- /v2 workstreams ------------------------------------------------------------------------------------------

WorkstreamStatusV2 = Literal["needs_you", "attention", "in_progress", "waiting", "done"]
UnitStateV2 = Literal["queued", "running", "gate_wait", "attention", "needs_input", "human", "done", "countersigned",
                      "merged"]
StageStatusV2 = Literal["pending", "running", "pass", "fail", "warn", "skipped"]
ToneV2 = Literal["ok", "bad", "warn", "info", "muted"]
UnitStageV2 = Literal["build", "mechanical_verification", "ai_verification", "merge_gate"]
_UNIT_STAGES = ("build", "mechanical_verification", "ai_verification", "merge_gate")
WORKSTREAM_NEEDS_MAX: Final = 3
_STATUS_TONE = {"needs_you": "warn", "attention": "bad", "in_progress": "info", "waiting": "muted", "done": "ok"}


def _non_negative(value: Optional[int], field: str) -> None:
    if value is not None and value < 0:
        raise ValueError(f"{field} must be a non-negative integer")


class FramingV2(BaseModel):
    model_config = _WIRE

    define: Optional[str]
    design: Optional[str]


class ChangeV2(BaseModel):
    model_config = _WIRE

    forge: Optional[str]
    change_id: int | str
    url: Optional[str]
    head_sha: Optional[str]


STATUS_LINE_MAX: Final = 80


class UnitNeedRefV2(BaseModel):
    """A needs-you `GET /v2/inbox` item a unit or a workstream's framing links to: ``item_id`` is that item's ``id``."""

    model_config = _WIRE

    item_id: str
    kind: InboxKindV2

    @field_validator("item_id")
    @classmethod
    def _text(cls, value: str) -> str:
        _non_blank(value, "item_id")
        return value


class FramingActiveV2(BaseModel):
    """The running Define or Design card of a workstream (live seconds = ``active_seconds + (now - anchor) / 1000``)."""

    model_config = _WIRE

    phase: Literal["define", "design"]
    label: str
    vendor: Optional[str]
    model_short: Optional[str]
    active_seconds: int = Field(ge=0)
    anchor_epoch_ms: Optional[int]


def _check_focus(scope: str, marks: list[Optional[bool]]) -> None:
    """``in_session`` marks: all ``null`` (no ``focus_session``; always in ``session`` scope) or all set."""
    if (scope == "session" or None in marks) and any(m is not None for m in marks):
        raise ValueError("in_session is set on every row with focus_session (scope=global only), else null")


def _check_unit_line(status_line: str, active_seconds: int, live_anchors_ms: list[int]) -> None:
    _non_blank(status_line, "status_line")
    if len(status_line) > STATUS_LINE_MAX:
        raise ValueError(f"status_line must be at most {STATUS_LINE_MAX} characters")
    _non_negative(active_seconds, "active_seconds")
    if live_anchors_ms != sorted(live_anchors_ms):
        raise ValueError("live_anchors_ms must ascend")


class UnitSummaryV2(BaseModel):
    """A unit row of a workstream summary: ``spine`` is its 4 stage statuses, Build .. Merge Gate; ``badge`` /
    ``tone`` / ``change`` / ``featured_stage`` are the unit detail's own."""

    model_config = _WIRE

    key: str
    title: str
    state: UnitStateV2
    spine: list[StageStatusV2]
    badge: str
    tone: Optional[ToneV2]
    change: Optional[ChangeV2]
    featured_stage: UnitStageV2
    status_line: str  # the served phase sentence (non-blank, <= 80 chars)
    active_seconds: int  # the unit detail's timers: live seconds = active_seconds + sum((now - a) / 1000)
    live_anchors_ms: list[int]
    need: Optional[UnitNeedRefV2]  # the unit's first needs-you inbox item

    @field_validator("spine")
    @classmethod
    def _four(cls, value: list[str]) -> list[str]:
        if len(value) != len(_UNIT_STAGES):
            raise ValueError("spine must hold exactly the 4 unit stages")
        return value

    @model_validator(mode="after")
    def _line(self) -> "UnitSummaryV2":
        _check_unit_line(self.status_line, self.active_seconds, self.live_anchors_ms)
        return self


def _check_workstream(status: str, tone: str, counts: tuple[Optional[int], ...]) -> None:
    if _STATUS_TONE[status] != tone:
        raise ValueError("tone must be the status tone")
    for value in counts:
        _non_negative(value, "counts and timestamps")


class WorkstreamNeedV2(BaseModel):
    """One needs-you gate of a workstream summary; ``item_id`` is the ``id`` of the same `GET /v2/inbox` item."""

    model_config = _WIRE

    item_id: str
    kind: InboxKindV2
    title: str
    unit_key: Optional[str]

    @field_validator("item_id", "title")
    @classmethod
    def _text(cls, value: str, info: ValidationInfo) -> str:
        _non_blank(value, str(info.field_name))
        return value


class WorkstreamSummaryV2(BaseModel):
    """`GET /v2/workstreams` item: a workstream summary (no cards, no rounds)."""

    model_config = _WIRE

    workstream: str
    title: str
    repo: Optional[str]
    mode: Optional[str]
    status: WorkstreamStatusV2
    status_label: str
    tone: ToneV2
    framing: FramingV2
    planned_units: Optional[int]
    done_units: int
    running_count: int
    needs_you_count: int
    audit_count: int = Field(ge=0)  # this workstream's open audit findings (never counted in needs_you_count)
    latest_activity_ms: Optional[int]
    created_ms: Optional[int]
    version: str
    needs: list[WorkstreamNeedV2]  # the first min(needs_you_count, 3) needs-you inbox items, in inbox order
    framing_need: Optional[UnitNeedRefV2]  # the first needs-you inbox item outside every unit
    framing_active: Optional[FramingActiveV2]
    in_session: Optional[bool]  # with `focus_session` only: the workstream is in that chat session's scope
    units: list[UnitSummaryV2]

    @model_validator(mode="after")
    def _consistent(self) -> "WorkstreamSummaryV2":
        _check_workstream(self.status, self.tone, (self.planned_units, self.done_units, self.running_count,
                                                   self.needs_you_count, self.latest_activity_ms, self.created_ms))
        _non_blank(self.title, "title")
        if len(self.needs) != min(self.needs_you_count, WORKSTREAM_NEEDS_MAX):
            raise ValueError(f"needs holds the first min(needs_you_count, {WORKSTREAM_NEEDS_MAX}) needs-you items")
        return self


class WorkstreamListResponse(BaseModel):
    """`GET /v2/workstreams`: one keyset page, newest first by creation time."""

    model_config = _WIRE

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


class StageV2(BaseModel):
    model_config = _WIRE

    stage: UnitStageV2
    label: str
    status: StageStatusV2
    started_ms: Optional[int]
    ended_ms: Optional[int]

    @model_validator(mode="after")
    def _ordered(self) -> "StageV2":
        if self.started_ms is not None and self.ended_ms is not None and self.ended_ms < self.started_ms:
            raise ValueError("ended_ms must not precede started_ms")
        return self


class CheckV2(BaseModel):
    model_config = _WIRE

    group: str
    name: str
    state: StageStatusV2
    url: Optional[str]  # a forge-reported https: link (CI rows only)
    repro_command: Optional[str]
    duration_seconds: Optional[float] = Field(ge=0)

    @field_validator("url")
    @classmethod
    def _https(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and (not value.startswith("https://") or any(ch.isspace() for ch in value)):
            raise ValueError("url must be an https: link")
        return value


class MergeGateCellV2(BaseModel):
    model_config = _WIRE

    key: str
    label: str
    state: ToneV2
    value: Optional[str]  # the cell's word ("Passed", "Approved", "Up to date", ...)


class MergeGateV2(BaseModel):
    model_config = _WIRE

    state: StageStatusV2
    method: Optional[str]
    head_sha: Optional[str]
    cells: list[MergeGateCellV2]
    snapshot_ms: Optional[int]
    stale: bool


class CardV2(BaseModel):
    """One card of a round: server-inferred ``vendor`` / ``model_short`` and integer timers (``anchor_epoch_ms``:
    start of the open run of a running card; live seconds = ``active_seconds + (now - anchor) / 1000``)."""

    model_config = _WIRE

    id: str
    phase: Optional[str]
    title: str
    status: str
    verdict: Optional[str]
    vendor: Optional[str]
    model_short: Optional[str]
    active_seconds: Optional[int]
    anchor_epoch_ms: Optional[int]
    panel_id: Optional[str]


class RoundV2(BaseModel):
    model_config = _WIRE

    index: int
    started_ms: Optional[int]
    ended_ms: Optional[int]
    duration_seconds: Optional[int]
    verdicts: dict[str, str]
    cards: list[CardV2]


class PanelLaneV2(BaseModel):
    model_config = _WIRE

    card_id: str
    phase: Optional[str]
    status: str
    verdict: Optional[str]
    vendor: Optional[str]
    model_short: Optional[str]


class PanelV2(BaseModel):
    model_config = _WIRE

    id: str
    consensus: str
    has_disagreement: bool
    dissent_lead: Optional[str]
    lanes: list[PanelLaneV2]


class CountersignV2(BaseModel):
    model_config = _WIRE

    id: str
    panel_id: Optional[str]


class RetryV2(BaseModel):
    """A queued or running Build retry: its 1-based ``round`` of ``max_rounds`` (``null`` when not configured)."""

    model_config = _WIRE

    round: int = Field(ge=1)
    max_rounds: Optional[int] = Field(ge=1)


class UnitDetailV2(BaseModel):
    """One delivery unit of `GET /v2/workstreams/{workstream}` (unclipped: every round and card). Timers are
    integer seconds; ``live_anchors_ms`` holds the open-run start of every running card (parallel lanes each count),
    so live active seconds = ``active_seconds + sum((now - a) / 1000)``; ``anchor_epoch_ms`` is the earliest."""

    model_config = _WIRE

    key: str
    title: str
    state: UnitStateV2
    spine: list[StageStatusV2]
    badge: str
    tone: Optional[ToneV2]
    change: Optional[ChangeV2]
    featured_stage: UnitStageV2
    fast_path: bool  # the governing receipt earned the Mechanical Checks-only fast path (display only)
    retry: Optional[RetryV2]
    stage_flow: list[StageV2]
    checks: list[CheckV2]
    merge_gate: Optional[MergeGateV2]
    rounds: list[RoundV2]
    panel: Optional[PanelV2]
    countersign: Optional[CountersignV2]
    actions: list[ActionV2]
    active_seconds: int
    wall_seconds: int
    anchor_epoch_ms: Optional[int]
    live_anchors_ms: list[int]
    status_line: str  # the served phase sentence (non-blank, <= 80 chars), the unit summary's own
    need: Optional[UnitNeedRefV2]  # the unit's first needs-you inbox item

    @model_validator(mode="after")
    def _consistent(self) -> "UnitDetailV2":
        if [s.stage for s in self.stage_flow] != list(_UNIT_STAGES) or [s.status for s in self.stage_flow] != \
                self.spine:
            raise ValueError("stage_flow must be the 4 unit stages in order and spine their statuses")
        _non_negative(self.active_seconds, "active_seconds")
        _non_negative(self.wall_seconds, "wall_seconds")
        if self.live_anchors_ms != sorted(self.live_anchors_ms) or \
                self.anchor_epoch_ms != (self.live_anchors_ms[0] if self.live_anchors_ms else None):
            raise ValueError("live_anchors_ms must ascend and anchor_epoch_ms be its first entry (else null)")
        _check_unit_line(self.status_line, self.active_seconds, self.live_anchors_ms)
        return self


class ArenaV2(BaseModel):
    model_config = _WIRE

    arena_id: str
    title: Optional[str]
    status: str
    target: str
    created_ms: Optional[int]
    candidate_count: int


class WorkstreamDetailResponse(BaseModel):
    """`GET /v2/workstreams/{workstream}`: the list summary fields plus unit detail, arenas and design actions."""

    model_config = _WIRE

    workstream: str
    title: str
    repo: Optional[str]
    mode: Optional[str]
    status: WorkstreamStatusV2
    status_label: str
    tone: ToneV2
    framing: FramingV2
    planned_units: Optional[int]
    done_units: int
    running_count: int
    needs_you_count: int
    audit_count: int = Field(ge=0)  # this workstream's open audit findings (never counted in needs_you_count)
    latest_activity_ms: Optional[int]
    created_ms: Optional[int]
    version: str
    units: list[UnitDetailV2]
    arenas: list[ArenaV2]
    framing_cards: list[CardV2]  # every Define / Design card outside every unit, oldest first
    actions: list[ActionV2]

    @model_validator(mode="after")
    def _consistent(self) -> "WorkstreamDetailResponse":
        _check_workstream(self.status, self.tone, (self.planned_units, self.done_units, self.running_count,
                                                   self.needs_you_count, self.latest_activity_ms, self.created_ms))
        _non_blank(self.title, "title")
        return self


class InboxItemV2(BaseModel):
    """One `GET /v2/inbox` item: something that needs (or soon needs) the owner, with its server-decided actions."""

    model_config = _WIRE

    id: str
    kind: InboxKindV2
    needs_you: bool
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

    @field_validator("id", "title", "sentence")
    @classmethod
    def _text(cls, value: str, info: ValidationInfo) -> str:
        _non_blank(value, str(info.field_name))
        return value

    @field_validator("deep_link")
    @classmethod
    def _relative_link(cls, value: str) -> str:
        return _check_endpoint(value)


class InboxResponse(BaseModel):
    """`GET /v2/inbox`: every attention item in scope (needs-you first) and its summary."""

    model_config = _WIRE

    scope: Literal["global", "session"]
    summary: AttentionSummaryV2
    items: list[InboxItemV2]
    version: str

    @model_validator(mode="after")
    def _summary_matches_items(self) -> "InboxResponse":
        needs = [i for i in self.items if i.needs_you]
        if self.summary.need_you_count != len(needs):
            raise ValueError("summary.need_you_count must equal the number of needs-you items")
        first = [(i.kind, i.title) for i in needs[:INBOX_PREVIEW_MAX]]
        if [(p.kind, p.title) for p in self.summary.preview] != first:
            raise ValueError("summary.preview must list the first needs-you items in order")
        if (self.scope == "session") != (self.summary.outside_need_you_count is not None):
            raise ValueError("summary.outside_need_you_count is set in session scope only")
        _check_focus(self.scope, [i.in_session for i in self.items])
        return self


class V2RefreshResponse(BaseModel):
    """`POST /v2/refresh` (``202``): which background refreshers this request started (``false``: none was due, one
    is already running, or no ``workstream`` was given for the Merge Gate refresher)."""

    model_config = _WIRE

    summaries_kicked: bool
    gate_refresh_kicked: bool
