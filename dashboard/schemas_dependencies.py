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
STACK_PARENT_SENTENCE: Final = "Its Build passed. It's stacked on {ref}, which hasn't landed yet."


class StackParentV2(_Wire):  # a stack_parent reason's proven unlanded parent Change: its #N / !N, forge URL, its Unit's key here
    ref: str = Field(pattern=r"^[#!][1-9][0-9]{0,9}$"); url: str = Field(max_length=2048, pattern=r"^https://[^\s\x00-\x1f\x7f]+$")
    unit_key: str = Field(min_length=1)


class QueueReasonV2(_Wire):  # why a Queued Unit waits (the first case the server proves); on: served keys it waits for
    kind: QueueReasonKindV2; sentence: str; on: list[str]
    parent: Optional[StackParentV2] = None  # set only for stack_parent; absent or null on the other kinds

    @model_validator(mode="after")
    def _literal(self) -> "QueueReasonV2":
        stacked = self.kind == "stack_parent"
        want = UPSTREAM_SENTENCES[len(self.on) > 1] if self.kind == "upstream_unit" else STACK_PARENT_SENTENCE.format(
            ref=self.parent.ref) if stacked and self.parent is not None else QUEUE_REASON_SENTENCES.get(self.kind)
        if self.sentence != want or (self.kind == "upstream_unit") != bool(self.on) or len(set(self.on)) != len(self.on):
            raise ValueError("sentence is the kind's literal sentence; on names distinct Units, only for upstream_unit")
        if stacked != (self.parent is not None):
            raise ValueError("parent is set exactly for a stack_parent reason")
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
    served = frozenset(keys)  # one index for every Unit's lookups
    if any(u.queue_reason is not None and (u.badge != "Queued" or u.key in u.queue_reason.on
                                           or not served.issuperset(u.queue_reason.on)) for u in units):
        raise ValueError("queue_reason is set only on a Queued Unit and names other served Units")
    if any(u.queue_reason is not None and u.queue_reason.parent is not None
           and (u.queue_reason.parent.unit_key == u.key or u.queue_reason.parent.unit_key not in served) for u in units):
        raise ValueError("a stack parent's unit_key names another served Unit")
    if plan is not None and (sorted([n.unit_key for n in plan.nodes if n.unit_key is not None] + plan.outside_unit_keys)
                             != sorted(keys) or plan.outside_unit_keys != [k for k in keys if k in plan.outside_unit_keys]):
        raise ValueError("dependency_plan places every served Unit exactly once, outside Units in served order")
