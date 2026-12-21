# The additive /v2 Unit-dependency wire models of `dashboard/schemas.py` (stdlib + Pydantic only, like it): a
# workstream's served `dependency_plan` (its spec's Task DAG), a Queued Unit's served `queue_reason` and a remote
# Unit's served `ci_freshness`.
#
# Never imported: `dashboard/schemas.py` is loaded by file path, so it runs this file in its own namespace after its
# shared base ``_Wire`` and before the models that use these. The models below are therefore that module's own (its
# ``__module__``, ``__all__`` and OpenAPI). No module docstring: it would replace that module's ``__doc__``. The
# TYPE_CHECKING import is for mypy only.

from typing import TYPE_CHECKING, Any, Final, Literal, Optional

from pydantic import Field, model_validator

if TYPE_CHECKING:
    from dashboard.schemas import _Wire


QueueReasonKindV2 = Literal["upstream_unit", "verify_not_started", "unknown"]
QUEUE_REASON_SENTENCES: Final = {"verify_not_started": "Its Build passed. Verify hasn't started yet.", "unknown": "We don't know why this Unit is queued."}
UPSTREAM_SENTENCES: Final = ("Waiting for this Unit to finish its Build:", "Waiting for these Units to finish their Build:")


class QueueReasonV2(_Wire):  # why a Queued Unit waits (the first case the server proves); on: served keys it waits for
    kind: QueueReasonKindV2; sentence: str; on: list[str]

    @model_validator(mode="after")
    def _literal(self) -> "QueueReasonV2":
        want = UPSTREAM_SENTENCES[len(self.on) > 1] if self.kind == "upstream_unit" else QUEUE_REASON_SENTENCES[self.kind]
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
    if any(u.queue_reason is not None and (u.badge != "Queued" or not set(u.queue_reason.on) <= set(keys) - {u.key})
           for u in units):
        raise ValueError("queue_reason is set only on a Queued Unit and names other served Units")
    if plan is not None and (sorted([n.unit_key for n in plan.nodes if n.unit_key is not None] + plan.outside_unit_keys)
                             != sorted(keys) or plan.outside_unit_keys != [k for k in keys if k in plan.outside_unit_keys]):
        raise ValueError("dependency_plan places every served Unit exactly once, outside Units in served order")


class CiFreshnessV2(_Wire):
    """When a refreshable remote Unit's CI was last observed and next eligible (UTC epoch ms), at the read: ``fresh``,
    ``expired`` (age only), ``unavailable`` (a failed forge read), ``outdated`` (another HEAD or before the Build) or
    ``missing``. ``last_ok_ms``: the last successful observation, never a failed attempt. Display only."""

    state: Literal["fresh", "expired", "unavailable", "outdated", "missing"]
    last_ok_ms: Optional[int] = Field(ge=0); refresh_at_ms: int = Field(ge=0)
