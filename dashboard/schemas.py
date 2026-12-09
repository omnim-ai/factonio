"""Pydantic wire schemas of the dashboard API, the single source of `src/desktop/types/api.generated.ts`.

Stdlib + Pydantic only (no `factonio`, no `fastapi`): `dashboard/plugin_api.py` and `tools/generate_api_types.py`
both load this file by path. Regenerate the TypeScript after any edit: `python3 tools/generate_api_types.py`.
"""

from typing import Any, Final, Optional

from pydantic import BaseModel, ConfigDict, ValidationInfo, field_validator, model_validator

__all__ = ["API_VERSION", "StatusResponse", "ActionDescriptor"]

# Bumped only on an authorized breaking change; additive fields and capabilities keep it.
API_VERSION: Final = 1

_WIRE = ConfigDict(extra="forbid", strict=True)


def _non_blank(value: Optional[str], field: str) -> None:
    if value is None or not value.strip():
        raise ValueError(f"{field} must be a non-blank string")
    if any(ord(ch) < 32 or ord(ch) == 0x7F for ch in value):
        raise ValueError(f"{field} must not contain NUL or control characters")


class StatusResponse(BaseModel):
    """`GET /status`: status pill summary plus the backend's API version and capability manifest."""

    model_config = _WIRE

    ok: bool
    repos_count: int
    counts: dict[str, int]
    models: dict[str, dict[str, Any]]
    cross_model_warning: Optional[str]
    api_version: int
    capabilities: list[str]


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
        if not value.startswith("/") or value.startswith("//") or "\\" in value:
            raise ValueError("endpoint must be a path starting with a single '/' (relative to /api/plugins/factonio)")
        if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 0x7F for ch in value):
            raise ValueError("endpoint must not contain whitespace or control characters")
        if ".." in value.split("?", 1)[0].split("/"):
            raise ValueError("endpoint must not contain '..' path segments")
        return value

    @model_validator(mode="after")
    def _disabled_reason_iff_disabled(self) -> "ActionDescriptor":
        if self.enabled and self.disabled_reason is not None:
            raise ValueError("disabled_reason must be null when enabled is true")
        if not self.enabled:
            _non_blank(self.disabled_reason, "disabled_reason")
        return self
