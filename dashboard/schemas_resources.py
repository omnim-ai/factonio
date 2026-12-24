# The `/v2/resources` wire models of `dashboard/schemas.py` (stdlib + Pydantic only, like it): the live host pools and
# the two-step replacement of their configured list.
#
# Never imported: `dashboard/schemas.py` runs this file in its own namespace after its shared base ``_Wire``, so these
# models are that module's own (its ``__module__``, ``__all__`` and OpenAPI). No module docstring: it would replace
# that module's ``__doc__``. The TYPE_CHECKING import is for mypy only.

from typing import TYPE_CHECKING, Literal, Optional

from pydantic import Field, model_validator

if TYPE_CHECKING:
    from dashboard.schemas import _Wire


class ResourceHolderV2(_Wire): slots: int = Field(ge=1)
class ResourceWaiterV2(_Wire): slots: int = Field(ge=1); reason: Literal["capacity", "ready", "fifo"]


class ResourceLimitV2(_Wire):  # one configured pool
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,47}$"); capacity: int = Field(ge=1, le=4096)


class ResourcePoolV2(ResourceLimitV2):
    """One pool now: an anonymous holder per active request in admission order, every waiter oldest first."""

    in_use: int = Field(ge=0); holders: list[ResourceHolderV2]; waiting: list[ResourceWaiterV2]

    @model_validator(mode="after")
    def _occupancy(self) -> "ResourcePoolV2":
        if self.in_use != sum(h.slots for h in self.holders) or self.in_use > self.capacity:
            raise ValueError("in_use is the slots of every holder, within capacity")
        return self


class ResourcesResponse(_Wire):
    """`GET /v2/resources`: every configured pool by name. ``revision`` names the configured list, never occupancy;
    ``can_edit`` says whether this caller may ask for a replacement, which is checked again on each request."""

    revision: str = Field(min_length=1); can_edit: bool; name_hint: str; capacity_hint: str
    resources: list[ResourcePoolV2]


class ResourcePreviewRequest(_Wire):
    """`PUT /v2/resources`, first step: preview replacing the whole list named by ``revision``."""

    revision: str; resources: list[ResourceLimitV2]; confirmed: Literal[False]


class ResourceConfirmRequest(_Wire):
    """`PUT /v2/resources`, second step: the previewed terms unchanged, with their ``preview``."""

    revision: str; resources: list[ResourceLimitV2]; confirmed: Literal[True]; preview: str


class ResourceReplacementResponse(_Wire):
    """`PUT /v2/resources`: the previewed list over its base ``revision``, or the saved list and its new one."""

    confirmed: bool; revision: str = Field(min_length=1); resources: list[ResourceLimitV2]; preview: Optional[str]

    @model_validator(mode="after")
    def _proof(self) -> "ResourceReplacementResponse":
        if self.confirmed != (self.preview is None) or self.preview == "":
            raise ValueError("preview is set exactly on an unconfirmed replacement")
        return self
