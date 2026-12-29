"""The facts of one definition. Only `decode` builds these records, so holding one means it was checked."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Union

SCHEMA_VERSION = 1
LOCAL = "local"
# What each aggregate forge kind (`vocabulary.DEFERRED_CRITERIA_KINDS`) promises, word for word: no other text fits it.
FORGE_OUTCOMES = {
    "forge_checks": "At least one check succeeds at the exact head and none fail or remain pending.",
    "forge_review": "At the exact head the Change is not a draft, has no unresolved review thread or outstanding change "
                    "request, and satisfies the forge review rules.",
}


class DefinitionRefused(ValueError):
    """Why a definition, or a view of it, is refused: fixed text that names a field by position and repeats no input."""


@dataclass(frozen=True)
class Unit:
    id: str
    title: str
    depends_on: frozenset[str]  # direct prerequisites


@dataclass(frozen=True)
class UnitScope:
    """The Units that own a criterion; several share it. Naming every Unit is still not `WorkstreamScope`."""

    units: frozenset[str]


@dataclass(frozen=True)
class WorkstreamScope:
    """A constraint on every delivery that no Unit owns."""


Scope = Union[UnitScope, WorkstreamScope]


@dataclass(frozen=True)
class UseCase:
    start: str
    action: str
    expected: str


@dataclass(frozen=True)
class Criterion:
    id: str
    kind: str  # `LOCAL` or a key of `FORGE_OUTCOMES`
    outcome: str
    scope: Scope
    cases: tuple[UseCase, ...]
    checks: tuple[str, ...]

    def applies_to(self, unit: str) -> bool:
        return isinstance(self.scope, WorkstreamScope) or unit in self.scope.units


@dataclass(frozen=True)
class Definition:
    title: str
    has_ui: bool
    units: tuple[Unit, ...]
    criteria: tuple[Criterion, ...]
    non_goals: tuple[str, ...]
    approach: str
    regression: Optional[str] = None
    gap_analysis: Optional[str] = None
    synthesis: Optional[str] = None
