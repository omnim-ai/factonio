# The additive /v2 shared-resource wire models of `dashboard/schemas.py` (stdlib + Pydantic only, like it): the
# `resources` block of `GET /v2/policy`, the `GET /v2/resources` board and the `PUT /v2/resources` result.
#
# Never imported: `dashboard/schemas.py` is loaded by file path, so it runs this file in its own namespace after its
# shared base ``_Wire`` and before `PolicyResponse`, which uses these. The models below are therefore that module's own
# (its ``__module__``, ``__all__`` and OpenAPI). No module docstring: it would replace that module's ``__doc__``. The
# TYPE_CHECKING import is for mypy only.

from typing import TYPE_CHECKING, Optional

from pydantic import Field, model_validator

if TYPE_CHECKING:
    from dashboard.schemas import _Wire


class SharedResourceV2(_Wire):
    """One owner-configured shared resource: its slot labels and live use from one `resources.db` snapshot."""

    name: str
    slots: list[str]
    in_use: int = Field(ge=0)
    queued: int = Field(ge=0)
    busy: list[str] = Field(description="Labels held right now, including removed slots still finishing.")
    retiring: list[str] = Field(description="Busy labels capacity no longer has: removed slots still finishing.")
    configured: bool = Field(description="Whether settings.resources configures it: only configured resources are "
                                         "the capacity a write replaces; a removed one still in use is not.")


class ResourcesPolicyV2(_Wire):
    """`settings.resources` (no items and the validation ``error`` when it is invalid), ``settings.resources_tab``
    and the name and slot rules in words for the editor."""

    tab: bool
    name_hint: str
    slot_hint: str
    max_slots: int = Field(ge=1, description="The most slots one resource may have, numbered or named.")
    items: list[SharedResourceV2]
    error: Optional[str]


class ResourceUserV2(_Wire):
    """A hook holding or waiting for a slot; ``title`` and ``workstream`` are empty when no board Card is known."""

    card_id: Optional[str]; title: str; workstream: str; hook: str; repo: str
    since: float = Field(description="Epoch seconds: when the slot was taken, or when the hook joined the queue.")


class ResourceQueueEntryV2(ResourceUserV2):
    needed: int = Field(ge=1)


class ResourceSlotV2(_Wire):
    label: str
    holder: Optional[ResourceUserV2]


class ResourceBoardItemV2(_Wire):
    name: str
    slots: list[ResourceSlotV2]
    retiring: list[ResourceSlotV2] = Field(description="Removed slots still held until their hooks end.")
    queue: list[ResourceQueueEntryV2]
    in_use: int = Field(ge=0, description="Slots held right now, removed slots still finishing included.")
    queued: int = Field(ge=0, description="Hooks waiting for this resource.")


class ResourcesBoardV2(_Wire):
    """`GET /v2/resources`: each slot's holder and each resource's FIFO queue (oldest first), sorted by name."""

    tab: bool
    items: list[ResourceBoardItemV2]
    error: Optional[str]


class ResourceAffectedV2(_Wire):
    """Busy labels of one resource that an edit removes (the server decides the set)."""

    name: str
    labels: list[str] = Field(min_length=1)


class ResourcesConfirmV2(_Wire):
    """What a previewed edit does to running hooks: the busy labels it removes, which drain (their hooks finish
    first, and the labels count toward the new limit until released)."""

    affected: list[ResourceAffectedV2]
    revision: str = Field(min_length=1, description="The configured list this preview was made over. The confirmed write "
                                                    "sends it back: a 409 conflict once another list is in force.")


class ResourcesWriteResponseV2(_Wire):
    """`PUT /v2/resources`: ``ok`` once written; a ``confirmed: false`` preview writes nothing and serves ``confirm``."""

    ok: bool
    resources: ResourcesPolicyV2
    confirm: Optional[ResourcesConfirmV2]

    @model_validator(mode="after")
    def _preview(self) -> "ResourcesWriteResponseV2":
        if self.ok == (self.confirm is not None):
            raise ValueError("a write serves no confirm; a preview serves one")
        return self
