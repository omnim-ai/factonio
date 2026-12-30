"""The Markdown documents of a `Definition`. Each is derived from the checked facts alone and is never input: authored
text appears exactly, inside code spans and fences it cannot close, so none of it can become a heading, an entry or HTML.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence, Set
from itertools import groupby

from .model import LOCAL, Criterion, Definition, DefinitionRefused, Unit, WorkstreamScope


def acceptance_view(definition: Definition) -> str:
    """The public Acceptance Contract of the whole definition."""
    return _public(definition, definition.criteria)


def unit_acceptance_view(definition: Definition, unit: str) -> str:
    """The public contract of the Unit with exactly this ID: what it owns or shares and every Workstream constraint. It
    says nothing about other Units, not even that a criterion is shared. `DefinitionRefused` for an unknown ID."""
    return _public(definition, applicable_criteria(definition, {unit}))


def combined_acceptance_view(definition: Definition, units: Set[str]) -> str:
    """The public contract of one delivery that combines exactly ``units``: each criterion of any of them once."""
    return _public(definition, applicable_criteria(definition, units))


def applicable_criteria(definition: Definition, units: Set[str]) -> list[Criterion]:
    """What a delivery of ``units`` must meet, in declared order. `DefinitionRefused` for an unknown ID or none."""
    if not units or not units <= {known.id for known in definition.units}:
        raise DefinitionRefused("unit_unknown: the definition declares no Unit with this ID.")
    return [c for c in definition.criteria if any(c.applies_to(unit) for unit in units)]


def specification_view(definition: Definition) -> str:
    """The whole plan, private text and assignments included."""
    private = (("Failing Regression Test", definition.regression),
               ("Verification Gap Analysis", definition.gap_analysis), ("Arena Synthesis", definition.synthesis))
    return "\n".join([
        f"# {_span(definition.title)}\n",
        _goals(definition.criteria),
        _non_goals(definition),
        "## Technical approach\n",
        f"UI change: {'yes' if definition.has_ui else 'no'}\n",
        _assignments(definition),
        f"### Approach\n\n{_fence(definition.approach)}",
        *(f"## {title}\n\n{_fence(text)}" for title, text in private if text is not None),
        _commands(definition.criteria),
        _dependencies(definition.units),
    ])


def _public(definition: Definition, criteria: Sequence[Criterion]) -> str:
    return "\n".join([_goals(criteria), _non_goals(definition), _commands(criteria)])


def _longest_run(text: str) -> int:
    return max((sum(1 for _ in run) for char, run in groupby(text) if char == "`"), default=0)


def _span(text: str) -> str:
    """``text`` as one code span. CommonMark strips one space from each end only when both have one."""
    ticks = "`" * (_longest_run(text) + 1)
    pad = " " if text[0] == "`" or text[-1] == "`" or (text[0] == text[-1] == " ") else ""
    return f"{ticks}{pad}{text}{pad}{ticks}"


def _fence(text: str) -> str:
    ticks = "`" * max(3, _longest_run(text) + 1)
    return f"{ticks}text\n{text}\n{ticks}\n"


def _goals(criteria: Iterable[Criterion]) -> str:
    return "## Goals and acceptance criteria\n\n" + "\n".join(map(_criterion, criteria))


def _criterion(criterion: Criterion) -> str:
    scope = "every delivery of the Workstream" if isinstance(criterion.scope, WorkstreamScope) else "Unit"
    cases = "".join(f"- Starting state: {_span(case.start)} Action: {_span(case.action)} Expected: {_span(case.expected)}\n"
                    for case in criterion.cases)
    return (f"### `{criterion.id}`\n\n- [ ] {_span(criterion.outcome)}\n- Kind: `{criterion.kind}`\n- Scope: {scope}\n\n"
            f"#### Use cases\n\n{cases}")


def _non_goals(definition: Definition) -> str:
    return "## Non-goals\n\n" + "".join(f"- {_span(text)}\n" for text in definition.non_goals)


def _commands(criteria: Iterable[Criterion]) -> str:
    return "## Verification commands\n\n" + "\n".join(map(_checks, criteria))


def _checks(criterion: Criterion) -> str:
    where = "" if criterion.kind == LOCAL else "Read from the forge at the exact head, not run locally:\n\n"
    return f"### `{criterion.id}`\n\n{where}" + "".join(f"- {_span(check)}\n" for check in criterion.checks)


def _assignments(definition: Definition) -> str:
    rows = "".join(f"| `{c.id}` | {_owners(c, definition.units)} |\n" for c in definition.criteria)
    return f"### Assignments\n\n| Criterion | Scope |\n| --- | --- |\n{rows}"


def _owners(criterion: Criterion, units: Sequence[Unit]) -> str:
    if isinstance(criterion.scope, WorkstreamScope):
        return "Workstream"
    owners = _ids(criterion.scope.units, units)
    return f"Shared by {owners}" if len(criterion.scope.units) > 1 else f"Owned by {owners}"


def _dependencies(units: Sequence[Unit]) -> str:
    return "## Task DAG\n\n" + "".join(
        f"{n}. `{unit.id}`: {_span(unit.title)} (depends on: {_ids(unit.depends_on, units) or 'none'})\n"
        for n, unit in enumerate(units, 1))


def _ids(chosen: frozenset[str], units: Sequence[Unit]) -> str:
    """The ``chosen`` IDs in declared order."""
    return ", ".join(f"`{unit.id}`" for unit in units if unit.id in chosen)
