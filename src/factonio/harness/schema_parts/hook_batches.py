"""Stdlib-only schedule of a schema-v4 ``hook_batches`` plan: its validation as a complete partition of the declared
hooks, its projection onto the hooks a run selected and the stop after a batch whose required hook did not pass.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence


def _canonical_name(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip()


def validate_hook_batches(value: Any, hooks: Any) -> list[list[str]]:
    """The schema-v4 ``hook_batches``: a non-empty list of non-empty lists naming every hook of the manifest's raw
    ``hooks`` array exactly once; ``ValueError`` (``hook_batches ...``) otherwise. The array must be explicit JSON
    objects with canonical names (no verify.md fallback, JSON string or name `validate_hooks` would normalize)."""
    if not isinstance(hooks, list) or not all(isinstance(h, dict) and _canonical_name(h.get("name")) for h in hooks):
        raise ValueError("hook_batches requires an explicit `hooks` array of objects whose names are non-blank strings "
                         "without surrounding whitespace")
    if not isinstance(value, list) or not value or not all(isinstance(batch, list) and batch for batch in value):
        raise ValueError("hook_batches must be a non-empty list of non-empty lists of hook names")
    members = [name for batch in value for name in batch]
    if not all(_canonical_name(name) for name in members):
        raise ValueError("hook_batches names must be non-blank strings without surrounding whitespace")
    declared = [h["name"] for h in hooks]
    for problem, names in (("names undeclared hook(s)", set(members).difference(declared)),
                           ("repeats hook(s)", {name for name in members if members.count(name) > 1}),
                           ("omits declared hook(s)", set(declared).difference(members))):
        if names:
            raise ValueError(f"hook_batches {problem} {', '.join(map(repr, sorted(names)))}; it must name every "
                             "declared hook exactly once")
    return [list(batch) for batch in value]


def declared_selection(declared: Sequence[dict[str, Any]], selected: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """``selected`` in declaration order; ``ValueError`` when an entry is not exactly one of the ``declared`` hooks
    (both `validate_hooks` results), so an unknown or substituted hook never runs under a schedule."""
    foreign = [hook["name"] for hook in selected if hook not in declared]
    if foreign:
        raise ValueError(f"hook(s) {', '.join(map(repr, foreign))} are not declared as given in the harness.json "
                         "whose hook_batches schedules them")
    return [hook for hook in declared if hook in selected]


def hook_batch_groups(batches: Optional[Sequence[Sequence[str]]], hooks: Sequence[Mapping[str, Any]]
                      ) -> list[tuple[int, ...]]:
    """The indexes of the selected ``hooks`` of each batch in schedule order, each group in ``hooks`` order; a batch
    without a selected hook is dropped. Without a schedule (``None``) every hook is one group."""
    if batches is None:
        return [tuple(range(len(hooks)))]
    groups = [tuple(index for index, hook in enumerate(hooks) if hook["name"] in batch) for batch in batches]
    return [group for group in groups if group]


def skipped_hooks(groups: Sequence[tuple[int, ...]], position: int, hooks: Sequence[Mapping[str, Any]],
                  results: Mapping[int, Mapping[str, Any]]) -> list[str]:
    """The names (``hooks`` order) of every hook after the completed group ``position`` when one of its required hooks
    has no passing result; ``[]`` when the next group may start or none is left."""
    if all(hooks[index]["optional"] or results[index]["ok"] is True for index in groups[position]):
        return []
    return [hooks[index]["name"] for index in sorted(index for group in groups[position + 1:] for index in group)]
