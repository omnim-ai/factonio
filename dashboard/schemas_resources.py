# The additive /v2 shared-resource wire models of `dashboard/schemas.py` (stdlib + Pydantic only, like it): the
# `resources` block of `GET /v2/policy`, the `GET /v2/resources` board and the `PUT /v2/resources` result.
#
# Never imported: `dashboard/schemas.py` is loaded by file path, so it runs this file in its own namespace after its
# shared base ``_Wire`` and before `PolicyResponse`, which uses these. The models below are therefore that module's own
# (its ``__module__``, ``__all__`` and OpenAPI). No module docstring: it would replace that module's ``__doc__``. The
# TYPE_CHECKING import is for mypy only.

from typing import TYPE_CHECKING, Literal, Optional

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
    """`settings.resources` (no items and the validation ``error`` when it is invalid), ``settings.resources_tab``,
    the name and slot rules in words for the editor, and whether this host can stop a hook on a removed slot."""

    tab: bool
    name_hint: str
    slot_hint: str
    items: list[SharedResourceV2]
    error: Optional[str]
    stop_supported: bool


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
    """What a previewed edit would do to running hooks: the busy labels it removes and the owner's choices for them
    (``finish`` lets them drain; ``stop`` only when the host can stop them, else ``stop_refusal`` says why not)."""

    affected: list[ResourceAffectedV2]
    choices: list[Literal["finish", "stop"]]
    stop_refusal: Optional[str]

    @model_validator(mode="after")
    def _choices(self) -> "ResourcesConfirmV2":
        if self.choices[:1] != ["finish"] or len(set(self.choices)) != len(self.choices) or (
                "stop" in self.choices and self.stop_refusal is not None):
            raise ValueError("choices start with finish; stop is never offered beside a stop refusal")
        return self


class ResourcesWriteResponseV2(_Wire):
    """`PUT /v2/resources`: ``ok`` once written (``stopping`` hooks asked to stop); a ``confirmed: false`` preview
    writes nothing and serves ``confirm``."""

    ok: bool
    resources: ResourcesPolicyV2
    stopping: int = Field(ge=0, description="Hooks asked to stop because they held a slot this write removed.")
    confirm: Optional[ResourcesConfirmV2]

    @model_validator(mode="after")
    def _preview(self) -> "ResourcesWriteResponseV2":
        if self.ok == (self.confirm is not None) or (not self.ok and self.stopping):
            raise ValueError("a write serves no confirm; a preview serves one and stops nothing")
        return self
