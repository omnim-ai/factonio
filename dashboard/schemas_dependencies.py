# The additive /v2 Unit-dependency wire models of `dashboard/schemas.py` (stdlib + Pydantic only, like it): a
# workstream's served `dependency_plan` (its spec's Task DAG) and a Queued Unit's served `queue_reason`.
#
# Never imported: `dashboard/schemas.py` is loaded by file path, so it runs this file in its own namespace after its
# shared base ``_Wire`` and before the models that use these. The models below are therefore that module's own (its
# ``__module__``, ``__all__`` and OpenAPI). No module docstring: it would replace that module's ``__doc__``. The
# TYPE_CHECKING import is for mypy only.

from typing import TYPE_CHECKING, Any, Final, Literal, Optional

from pydantic import Field, model_validator

if TYPE_CHECKING:
    from dashboard.schemas import _Wire


QueueReasonKindV2 = Literal["upstream_unit", "stack_parent", "verify_not_started", "unknown"]
QUEUE_REASON_SENTENCES: Final = {"verify_not_started": "Its Build passed. Verify hasn't started yet.", "unknown": "We don't know why this Unit is queued."}
UPSTREAM_SENTENCES: Final = ("Waiting for this Unit to finish its Build:", "Waiting for these Units to finish their Build:")
STACK_SENTENCE: Final = "Its Build passed. It's stacked on {ref}, which hasn't landed yet."


class QueueParentV2(_Wire):  # the unlanded PR (#N) or MR (!N) a Unit is stacked on; unit_key: always null (no parent Unit is named)
    ref: str = Field(pattern=r"^[#!][1-9][0-9]*$")
    url: str = Field(pattern=r"^https://[a-z0-9.-]+(:[0-9]+)?(/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull|(/[A-Za-z0-9_.-]+){2,}/-/merge_requests)/[1-9][0-9]*$")
    unit_key: Optional[str]

    @model_validator(mode="after")
    def _one_change(self) -> "QueueParentV2":
        path = "/pull/" if self.ref[0] == "#" else "/-/merge_requests/"
        if not self.url.endswith(path + self.ref[1:]) or self.unit_key is not None:
            raise ValueError("a stack parent is one forge Change: ref and url name the same number, unit_key is null")
        return self


class QueueReasonV2(_Wire):  # why a Queued Unit waits (the first case the server proves); on: served keys it waits for
    kind: QueueReasonKindV2; sentence: str; on: list[str]; parent: Optional[QueueParentV2] = None  # parent: stack_parent's Change only

    @model_validator(mode="after")
    def _literal(self) -> "QueueReasonV2":
        if (self.kind == "stack_parent") != (self.parent is not None):
            raise ValueError("parent is set exactly for stack_parent")
        want = STACK_SENTENCE.format(ref=self.parent.ref) if self.parent is not None else \
            UPSTREAM_SENTENCES[len(self.on) > 1] if self.kind == "upstream_unit" else QUEUE_REASON_SENTENCES[self.kind]
        if self.sentence != want or (self.kind == "upstream_unit") != bool(self.on) or len(set(self.on)) != len(self.on):
            raise ValueError("sentence is the kind's literal sentence; on names distinct Units, only for upstream_unit")
        return self


class DependencyNodeV2(_Wire): number: int = Field(ge=1); title: str = Field(min_length=1); unit_key: Optional[str]; depends_on: list[int]


class DependencyPlanV2(_Wire):  # the spec's Task DAG in its order (intent, never why a Unit waits); unit_key null: no Unit yet
    nodes: list[DependencyNodeV2] = Field(min_length=1); outside_unit_keys: list[str]  # depends_on: direct parents' numbers

    @model_validator(mode="after")
    def _graph(self) -> "DependencyPlanV2":
        numbers = [n.number for n in self.nodes]
        if len(set(numbers)) != len(numbers) or any(p == n.number or p not in numbers or n.depends_on.count(p) > 1
                                                    for n in self.nodes for p in n.depends_on):
            raise ValueError("plan numbers are unique and depends_on names other nodes, once each")
        return self


def _check_dependencies(plan: Optional[DependencyPlanV2], units: list[Any]) -> None:
    keys = [u.key for u in units]
    known = set(keys)  # built once: validation stays linear in the Units
    if any(u.queue_reason is not None and (u.badge != "Queued" or u.key in u.queue_reason.on or not known.issuperset(u.queue_reason.on))
           for u in units):
        raise ValueError("queue_reason is set only on a Queued Unit and names other served Units")
    outside = set(plan.outside_unit_keys) if plan is not None else set()
    if plan is not None and (sorted([n.unit_key for n in plan.nodes if n.unit_key is not None] + plan.outside_unit_keys)
                             != sorted(keys) or plan.outside_unit_keys != [k for k in keys if k in outside]):
        raise ValueError("dependency_plan places every served Unit exactly once, outside Units in served order")
