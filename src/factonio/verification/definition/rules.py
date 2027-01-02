"""What must hold between the facts of one definition, and between it and the versions before it."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from ...foundation.validators import MAX_PLAN_UNITS, is_acyclic
from .model import LOCAL, Definition, DefinitionRefused, UnitScope


def check_definition(definition: Definition) -> None:
    """`DefinitionRefused` unless identities are distinct, references resolve, dependencies end and every Unit has a
    local outcome to deliver."""
    if len(definition.units) > MAX_PLAN_UNITS:
        raise DefinitionRefused(f"definition_units: units must hold at most {MAX_PLAN_UNITS} Units.")
    _distinct("units", "id", [unit.id for unit in definition.units])
    _distinct("criteria", "id", [criterion.id for criterion in definition.criteria])
    _distinct("criteria", "outcome", [criterion.outcome for criterion in definition.criteria])
    _check_references(definition)
    if not is_acyclic({unit.id: unit.depends_on for unit in definition.units}):
        raise DefinitionRefused("definition_cycle: the Unit dependencies form a cycle.")
    for i, unit in enumerate(definition.units):
        if not any(c.kind == LOCAL and c.applies_to(unit.id) for c in definition.criteria):
            raise DefinitionRefused(f"definition_unit_empty: no local criterion applies to units[{i}]; clarify what it "
                                    "delivers.")


def _distinct(array: str, field: str, values: Sequence[str]) -> None:
    seen: dict[str, int] = {}
    for i, value in enumerate(values):
        first = seen.setdefault(value, i)
        if first != i:
            raise DefinitionRefused(f"definition_duplicate: {array}[{i}].{field} repeats {array}[{first}].{field}.")


def _check_references(definition: Definition) -> None:
    known = {unit.id for unit in definition.units}
    for i, unit in enumerate(definition.units):
        if not unit.depends_on <= known:
            raise DefinitionRefused(f"definition_reference: units[{i}].depends_on names a Unit that is not declared.")
        if unit.id in unit.depends_on:
            raise DefinitionRefused(f"definition_cycle: units[{i}] depends on itself.")
    for i, criterion in enumerate(definition.criteria):
        if isinstance(criterion.scope, UnitScope) and not criterion.scope.units <= known:
            raise DefinitionRefused(f"definition_reference: criteria[{i}].scope names a Unit that is not declared.")


def check_lineage(definition: Definition, earlier: Iterable[Definition]) -> None:
    """`DefinitionRefused` when ``definition`` gives an outcome of an ``earlier`` version (oldest first) another ID, or
    uses an ID again that the newest of them no longer has."""
    def pairs(version: Definition) -> list[tuple[str, str]]:
        return [(c.id, c.outcome) for c in version.criteria]

    check_outcome_ids(pairs(definition), map(pairs, earlier))


def check_outcome_ids(proposed: Sequence[tuple[str, str]], earlier: Iterable[Sequence[tuple[str, str]]]) -> None:
    """The same ID constraint for checked outcomes and for their original keyed marks."""
    ids: dict[str, str] = {}
    known: set[str] = set()
    current: set[str] = set()
    for version in earlier:
        ids.update({outcome: key for key, outcome in version})
        current = {key for key, _ in version}
        known |= current
    for i, (key, outcome) in enumerate(proposed):
        if ids.get(outcome, key) != key:
            raise DefinitionRefused(f"definition_lineage: criteria[{i}] gives an earlier outcome another ID.")
        if key in known - current:
            raise DefinitionRefused(f"definition_lineage: criteria[{i}].id was retired by an earlier version.")
