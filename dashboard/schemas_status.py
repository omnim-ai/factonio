# `GET /status` and the decision-host wire models of `dashboard/schemas.py` (stdlib + Pydantic only, like it): the
# status response with its `decision_support` report, and the disposable `/v2/decision-host/probes/*` probe.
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
    """A disposable decision-host probe: harmless question, exact terms digest, open choices, receipt, continuation.
    The last four are served only for a Desktop test (absent on every other probe): ``can_reserve`` is this request's
    eligibility, never authorization of a later one, and ``can_submit`` is false (no choice without a reservation)."""

    id: str; version: str; kind: Literal["decision_host_probe"]
    state: Literal["open", "decided", "expired"]
    question: str; effect: str; expires_at: str; terms_digest: str; driver: bool
    choices: list[DecisionHostChoiceV1]; intent_prefix_chars: int = Field(ge=1)
    receipt: Optional[DecisionHostReceiptV1]
    continuation: Literal["not_requested", "not_started", "accepted", "not_delivered", "unknown"]
    desktop_test: bool = False; can_submit: bool = False; can_reserve: bool = False; reserved: bool = False


class DecisionHostProbeResponse(_Wire): request: DecisionHostProbeV1


class DecisionHostReservationResponse(_Wire): request: DecisionHostProbeV1; attempt_id: str; reservation_id: str


class DecisionHostChoiceResponse(_Wire):
    request: DecisionHostProbeV1; receipt: DecisionHostReceiptV1; replayed: bool
