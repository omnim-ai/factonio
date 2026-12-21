# `GET /status` and the decision-host wire models of `dashboard/schemas.py` (stdlib + Pydantic only, like it): the
# status response with its `decision_support` report, the disposable `/v2/decision-host/probes/*` probe and the
# `/v2/decision-requests/*` request, receipt and intent models.
#
# Never imported: `dashboard/schemas.py` runs this file in its own namespace after `AttentionSummaryV2`, so these
# models are that module's own (its ``__module__``, ``__all__`` and OpenAPI). No module docstring: it would replace
# that module's ``__doc__``. The TYPE_CHECKING import is for mypy only.

from typing import TYPE_CHECKING, Any, Literal, Optional

from pydantic import Field, model_validator

if TYPE_CHECKING:
    from dashboard.schemas import AttentionSummaryV2, _Wire


class DecisionSupportV1(_Wire):
    """One surface of the current installation: ``supported`` / ``unavailable`` / ``unproven`` with a safe reason
    (null only when supported) and what it can do. Describes the installation, never authority for one caller."""

    state: Literal["supported", "unavailable", "unproven"]
    reason: Optional[str]
    owner_input: bool; review: bool; edit_in_place: bool; driver: bool

    @model_validator(mode="after")
    def _reasoned(self) -> "DecisionSupportV1":
        if (self.state == "supported") != (self.reason is None):
            raise ValueError("reason is null exactly when the surface is supported")
        return self


class DecisionSupportReportV1(_Wire):
    desktop: DecisionSupportV1; dashboard: DecisionSupportV1; cli: DecisionSupportV1; mobile: DecisionSupportV1


class StatusResponse(_Wire):
    """`GET /status`: status pill, API version, capabilities, the global inbox summary (null: store unreadable) and
    `decision_support` by surface."""

    ok: bool; repos_count: int; counts: dict[str, int]; models: dict[str, dict[str, Any]]
    cross_model_warning: Optional[str]; api_version: int; capabilities: list[str]
    attention: Optional[AttentionSummaryV2]
    decision_support: DecisionSupportReportV1

    @model_validator(mode="after")
    def _global_attention(self) -> "StatusResponse":
        if self.attention is not None and self.attention.outside_need_you_count is not None:
            raise ValueError("attention is the global summary: outside_need_you_count must be null")
        return self


class DecisionHostChoiceV1(_Wire):
    """One open choice of a probe; ``intent`` is the binding digest a client sends back for exactly this choice."""

    id: str; label: str; intent: str


class DecisionHostReceiptV1(_Wire): id: str; choice: str; surface: str; recorded_at: str


class DecisionHostProbeV1(_Wire):
    """A disposable decision-host probe: harmless question, exact terms digest, open choices, receipt, continuation."""

    id: str; version: str; kind: Literal["decision_host_probe"]
    state: Literal["open", "decided", "expired"]
    question: str; effect: str; expires_at: str; terms_digest: str; driver: bool
    choices: list[DecisionHostChoiceV1]; intent_prefix_chars: int = Field(ge=1)
    receipt: Optional[DecisionHostReceiptV1]
    continuation: Literal["not_requested", "not_started", "accepted", "not_delivered", "unknown"]


class DecisionHostProbeResponse(_Wire): request: DecisionHostProbeV1


class DecisionHostChoiceResponse(_Wire):
    request: DecisionHostProbeV1; receipt: DecisionHostReceiptV1; replayed: bool


DecisionRequestStateV1 = Literal["pending", "deferred", "declined", "changes_requested", "dismissed", "decided",
                                 "resolved", "stale"]


class DecisionScopeRefV1(_Wire): id: str; label: Optional[str]


class DecisionScopeV1(_Wire):
    """The public scope of a request: its Repository plus each applicable subject level (null when not applicable)."""

    repo: str; repository: Optional[DecisionScopeRefV1]; workstream: Optional[DecisionScopeRefV1]
    stage: Optional[DecisionScopeRefV1]; unit: Optional[DecisionScopeRefV1]; card: Optional[DecisionScopeRefV1]


class DecisionRequestSummaryV1(_Wire):
    """The compact summary of one decision request on its inbox item; ``counted``: an owner count (open, needs you)."""

    id: str; version: str; kind: str; state: DecisionRequestStateV1; question: Optional[str]
    scope: DecisionScopeV1; quiet: bool; detail_url: str; counted: bool = False

    @model_validator(mode="after")
    def _counted_open(self) -> "DecisionRequestSummaryV1":
        if self.counted and self.state not in ("pending", "deferred"):
            raise ValueError("only a pending or deferred request is counted")
        return self


class DecisionInputV1(_Wire): name: str; label: str; type: Literal["text"]; required: bool; max_length: int = Field(ge=1)


class DecisionActionV1(_Wire):
    """One served choice: stable id, typed inputs, confirmation, consequence and (disabled) reason. ``intent`` is the
    binding of an enabled choice without inputs; a choice with inputs is prepared once they are typed."""

    choice: str; label: str; consequence: str; confirmation: Literal["single", "hold"]
    inputs: list[DecisionInputV1]; enabled: bool; disabled_reason: Optional[str]; intent: Optional[str]

    @model_validator(mode="after")
    def _reasoned(self) -> "DecisionActionV1":
        if self.enabled == (self.disabled_reason is not None) or (self.intent is not None and not self.enabled):
            raise ValueError("a disabled choice has a reason and no intent; an enabled one has no reason")
        return self


class DecisionRecommendationV1(_Wire): choice: str; rationale: Optional[str]; source: Literal["proposal"]


class DecisionEvidenceV1(_Wire): label: Optional[str]; text: Optional[str]; source: Literal["fact"]


class DecisionReceiptV1(_Wire):
    id: str; request_id: str; choice: str; outcome: str; recorded_at: Optional[str]; actor: Literal["owner"]


class DecisionHistoryV1(_Wire):
    """One separate history entry: proposal, owner choice, retirement, supersession or effect step."""

    id: str; kind: Literal["proposal", "choice", "retired", "superseded", "effect"]; at: Optional[str]
    actor: Literal["owner", "factonio"]; revision: Optional[int] = None; choice: Optional[str] = None
    reason: Optional[str] = None; step: Optional[str] = None; phase: Optional[str] = None
    outcome: Optional[str] = None


class DecisionProgressV1(_Wire): state: str


class DecisionRequestDetailV1(_Wire):
    """The full safe detail of one request, including a closed or retired request's explanation and receipts."""

    id: str; version: str; kind: str; state: DecisionRequestStateV1; question: Optional[str]
    scope: DecisionScopeV1; quiet: bool; detail_url: str; revision: int = Field(ge=1); why: Optional[str]
    answerer: Literal["owner"]; recommendation: Optional[DecisionRecommendationV1]; alternatives: list[str]
    evidence: list[DecisionEvidenceV1]; actions: list[DecisionActionV1]; explanation: Optional[str]
    receipts: list[DecisionReceiptV1]; history: list[DecisionHistoryV1]; execution: DecisionProgressV1
    continuation: DecisionProgressV1


class DecisionRequestResponse(_Wire): request: DecisionRequestDetailV1


class DecisionRequestChoiceResponse(_Wire):
    request: Optional[DecisionRequestDetailV1]; receipt: DecisionReceiptV1; replayed: bool


class DecisionIntentResponse(_Wire): request_id: str; version: str; choice: str; intent: str
