# The served `/v2` actions and the owner decisions posted from them, of `dashboard/schemas.py` (stdlib + Pydantic only,
# like it): `ActionV2`, then the exact bodies and results of `POST /v2/plan-decision`, `/v2/promise-approval`,
# `/v2/merge-only-limit` and `/specialists/rerun`.
#
# Never imported: `dashboard/schemas.py` runs this file in its own namespace after its shared base ``_Wire`` and checks,
# so these models are that module's own (its ``__module__``, ``__all__`` and OpenAPI). No module docstring: it would
# replace that module's ``__doc__``. The TYPE_CHECKING import is for mypy only.

from typing import TYPE_CHECKING, Annotated, Literal, Optional

from pydantic import Field, field_validator, model_validator

if TYPE_CHECKING:
    from dashboard.schemas import _check_disabled_reason, _check_endpoint, _non_blank_text, _Wire


class ActionInputV2(_Wire):
    """A value the human supplies before posting an `ActionV2` (posted under ``name`` beside the pins)."""

    name: str; label: str; type: Literal["text", "multiline"]
    required: bool
    max_length: int = Field(ge=1)
    initial: Optional[str] = None  # what the field starts with (a recorded request that still has to be delivered)

    _text = field_validator("name", "label")(staticmethod(_non_blank_text))


class DeliveryTermsV2(_Wire):
    """Both endpoints and the full commit of a delivery through an integration branch, to show before it is confirmed.
    ``creates_base``: publishing first creates the fork's integration branch."""

    source_repo: str; source_branch: str; target: Literal["integration", "upstream"]; target_repo: str; base_branch: str
    head_sha: str; creates_base: bool = False; change_id: Optional[int] = None; method: Optional[str] = None


class IntegrationFieldsV2(_Wire):
    """The integration branch of a Workstream, as named status shows it (all absent from an older backend). ``unknown`` is
    never direct delivery: nothing can be delivered until ``integration_error`` is resolved."""

    integration_remote: Optional[str] = None; integration_repo: Optional[str] = None; integration_branch: Optional[str] = None
    integration_publish_policy: Optional[Literal["ask", "auto"]] = None  # effective; null: the stored value is invalid
    integration_merge_policy: Optional[Literal["ask", "auto"]] = None
    binding_revision: Optional[str] = None; integration_state: Optional[Literal["bound", "unbound", "unknown"]] = None
    integration_error: Optional[str] = None


class ActionV2(_Wire):
    """A server-decided `/v2` action: POST ``{**pins, **inputs, "confirmed": true}`` to ``endpoint``, plus an
    ``idempotency_key`` iff ``accepts_idempotency_key``."""

    kind: str  # open enum: clients ignore kinds they do not know
    label: str; consequence_label: str; enabled: bool; disabled_reason: Optional[str]
    endpoint: str  # relative to /api/plugins/factonio
    method: Literal["POST", "PATCH"]; pins: dict[str, str | int | bool | list[str] | None]
    inputs: list[ActionInputV2]; confirmation: Literal["none", "hold_or_sha", "confirm"]
    accepts_idempotency_key: bool; terms: Optional[DeliveryTermsV2] = None  # of a bound Workstream's delivery only

    _text = field_validator("kind", "label", "consequence_label")(staticmethod(_non_blank_text))
    _relative_endpoint = field_validator("endpoint")(staticmethod(_check_endpoint))

    @model_validator(mode="after")
    def _consistent(self) -> "ActionV2":
        _check_disabled_reason(self.enabled, self.disabled_reason)
        names = [i.name for i in self.inputs]
        if len(names) != len(set(names)) or set(names) & {*self.pins, "confirmed"} or "confirmed" in self.pins:
            raise ValueError("input names must be unique and never shadow a pin or 'confirmed'")
        return self


# --- owner decisions: a body is exactly the served pins, the declared inputs and ``confirmed: true`` ---

_IDENT = r"^[^\s\x00-\x1f\x7f-\x9f]([^\x00-\x1f\x7f-\x9f]*[^\s\x00-\x1f\x7f-\x9f])?$"  # one line of visible text, without surrounding whitespace
_Ident = Annotated[str, Field(min_length=1, max_length=200, pattern=_IDENT)]
_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_Commit = Annotated[str, Field(min_length=40, max_length=64, pattern=r"^[0-9a-f]+$")]  # the route also checks a full SHA
_Positive = Annotated[int, Field(ge=1)]
_Count = Annotated[int, Field(ge=0)]
_Why = Annotated[str, Field(min_length=1, max_length=4000, pattern=r"\S")]


class PlanDecisionRequest(_Wire):
    """`POST /v2/plan-decision`: the owner's choice on one exact plan; ``why`` exactly for ``request-changes``."""

    repo: _Ident; workstream: _Ident; producer_card_id: _Ident; run_id: _Positive; version: _Digest
    period: str = Field(pattern=r"^[0-9a-f]{32}$"); generation: _Count; terms_digest: _Digest
    choice: Literal["approve", "hold", "request-changes"]; confirmed: Literal[True]
    why: Optional[str] = Field(default=None, min_length=1, max_length=4000, pattern=r"\S")

    @model_validator(mode="after")
    def _feedback(self) -> "PlanDecisionRequest":
        if ("why" in self.model_fields_set) != (self.choice == "request-changes") or ("why" in self.model_fields_set and self.why is None):
            raise ValueError("why is required for request-changes and refused for any other choice")
        return self


class PromiseApprovalRequest(_Wire):
    """`POST /v2/promise-approval`: the owner's approval of one amendment Card's promise change, in its current wait."""

    repo: _Ident; workstream: _Ident; unit: Optional[str] = Field(min_length=1, max_length=200, pattern=_IDENT); amendment_card_id: _Ident
    reason: Literal["approach", "scenario_fix"]; promise_digest: _Digest; wait_digest: _Digest; why: _Why
    confirmed: Literal[True]


class MergeOnlyLimitRequest(_Wire):
    """`POST /v2/merge-only-limit`: the owner's one answer to a merge-only question past the cap."""

    repo: _Ident; workstream: _Ident; unit: Optional[str] = Field(min_length=1, max_length=200, pattern=_IDENT); request_id: _Ident; change_id: _Positive
    source_card_id: _Ident; head_sha: _Commit; base_sha: _Commit; count_used: _Count; cap: _Positive
    terms_digest: _Digest; choice: Literal["grant", "decline"]; why: _Why; confirmed: Literal[True]


class SpecialistAttemptV2(_Wire):
    """One recorded attempt of a specialist reviewer; ``why`` is null for the round's own first one."""

    attempt: _Positive; card_id: Optional[str]; ts: Optional[str]; actor: Optional[str]; why: Optional[str]
    state: str; verdict: Optional[str]; reason: Optional[str]; findings: list[str]


class SpecialistRerunRequest(_Wire):
    """`POST /specialists/rerun`: every pin of the served ``rerun_specialist`` action (an implicit Unit and an absent
    required policy revision as ``null``), the reason and the confirmation. The idempotency key is required, here or in the
    ``Idempotency-Key`` header; sent in both, they must match."""

    repo: _Ident; workstream: _Ident; unit: Optional[str] = Field(min_length=1, max_length=200, pattern=_IDENT)
    change_id: int | str; round_id: _Ident; expected_attempt: _Positive; reviewer_id: _Ident
    expected_head_sha: _Commit; base_branch: str = Field(min_length=1, pattern=_IDENT)  # as long as Git allows
    policy_revision: Optional[str] = Field(pattern=r"^[0-9a-f]{64}$")
    why: _Why; confirmed: Literal[True]
    idempotency_key: Optional[str] = Field(default=None, min_length=1, max_length=128)

    @field_validator("change_id")
    @classmethod
    def _change(cls, value: int | str) -> int | str:
        if value < 1 if isinstance(value, int) else not value.strip():
            raise ValueError("change_id must be a positive Change number or a branch name")
        return value


class SpecialistRerunResponse(_Wire):
    """201 for a new attempt, 200 with ``replayed`` for the same keyed request again: its original receipt."""

    ok: Literal[True]; decision_id: str; round_id: str; reviewer_id: str; attempt: _Positive; card_id: str
    retries: _Count; retries_remaining: _Count; max_retries: _Positive; replayed: Optional[Literal[True]] = None


class SpecialistRerunErrorDetail(_Wire):
    """``code`` and ``message``; at the Retry limit also what the Unit waits for."""

    code: Literal["forbidden", "invalid_request", "not_found", "conflict", "forge_unavailable", "store_unavailable"]
    message: str; awaiting: Optional[str] = None; assessment_task_id: Optional[str] = None
    retries_used: Optional[int] = None; max_retries: Optional[int] = None; retry_decision_id: Optional[str] = None


class SpecialistRerunError(_Wire): detail: SpecialistRerunErrorDetail


class PromiseApprovalResponse(_Wire):  # 201: recorded once per amendment Card, so never a replay
    ok: Literal[True]; decision_id: str; workstream: str; replayed: bool; message: str


class MergeOnlyLimitResponse(PromiseApprovalResponse):
    """201 for a new answer, 200 for the same one again (the original decision; its first reason stands)."""


class PlanDecisionResponse(PromiseApprovalResponse):
    """201 for a new choice, 200 for the same one again. A request for changes also says whether a Define Card delivers
    it: ``pending`` with no Card means recorded, and the same confirmation again finishes the delivery."""

    delivery: Optional[Literal["delivered", "pending"]] = None; revision_card_id: Optional[str] = None

    @model_validator(mode="after")
    def _delivered(self) -> "PlanDecisionResponse":
        if (self.delivery == "delivered") != (self.revision_card_id is not None):
            raise ValueError("revision_card_id names the Card exactly when the request is delivered")
        return self
