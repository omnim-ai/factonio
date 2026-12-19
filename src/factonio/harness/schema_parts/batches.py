"""Stdlib-only schema-v5 ordered hook batches: the one schedule policy that validation, owner approval, gate
loosening and execution share.

A hook's ``batch`` is a positive JSON integer; equal numbers form one group and groups run in ascending order, each
finishing before the next is admitted. A completed required failure in a group stops every later group. Without
any ``batch`` every hook forms a single group (today's flat execution).
"""

from __future__ import annotations

from bisect import bisect_left
from typing import Any, Iterable, Mapping, Optional, Sequence


# The schema-v5 hook key (listed in `constants.HOOK_KEYS`): bound to the approval digest and compared by gate
# loosening, unlike the scheduling hint `exclusive`.
BATCH_KEY = "batch"


def validate_batch(value: Any, label: str) -> int:
    """A real ``int`` (never ``bool``) of at least 1; ``ValueError`` naming ``label`` otherwise (the value is shown
    only by type, so a huge or untrusted string never reaches the message)."""
    if type(value) is not int or value < 1:
        shown = repr(value) if type(value) is int else f"a {type(value).__name__}"
        raise ValueError(f"{label}.batch must be a positive JSON integer (1, 2, ...); got {shown}")
    return value


def reject_duplicate_batch(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """JSON ``object_pairs_hook``: an object repeating ``batch`` is a conflicting declaration, never last-wins."""
    if sum(1 for key, _ in pairs if key == BATCH_KEY) > 1:
        raise ValueError(f"a hook declares `{BATCH_KEY}` more than once")
    return dict(pairs)


def batch_partition_error(hooks: Sequence[Mapping[str, Any]], *, dense: bool = True) -> Optional[str]:
    """Why validated ``hooks`` (each `batch` already a positive int) do not form a complete schedule, else ``None``:
    once any hook declares ``batch`` every hook must, and (when ``dense``, i.e. not a subset of an already validated
    plan such as its required hooks) the numbers used must be exactly 1..N without gaps."""
    batched = [h for h in hooks if BATCH_KEY in h]
    if not batched:
        return None
    missing = [str(h["name"]) for h in hooks if BATCH_KEY not in h]
    if missing:
        return (f"partial batch schedule: hook(s) {', '.join(map(repr, missing))} declare no `{BATCH_KEY}`; once "
                f"any hook declares `{BATCH_KEY}`, every hook must")
    if not dense:
        return None
    first: dict[int, str] = {}
    for hook in batched:
        first.setdefault(hook[BATCH_KEY], str(hook["name"]))
    for expected, number in enumerate(sorted(first), start=1):
        if number != expected:
            return (f"hook batches must be numbered 1..N without gaps: hook {first[number]!r} follows batch "
                    f"{expected - 1}, but no hook declares batch {expected}")
    return None


def batch_groups(hooks: Sequence[Mapping[str, Any]]) -> list[tuple[int, ...]]:
    """Indices of ``hooks`` grouped by ascending ``batch`` (declaration order inside each group); a list without any
    ``batch`` is one group, an empty list none. Works on a filtered subset: absent numbers form no group."""
    if not hooks:
        return []
    if not any(BATCH_KEY in h for h in hooks):
        return [tuple(range(len(hooks)))]
    groups: dict[int, list[int]] = {}
    for index, hook in enumerate(hooks):
        groups.setdefault(hook[BATCH_KEY], []).append(index)
    return [tuple(groups[number]) for number in sorted(groups)]


def stops_after(entries: Iterable[Mapping[str, Any]]) -> bool:
    """Whether a finished group's completed ``entries`` block every later group: a required one did not pass."""
    return any(e.get("ok") is not True and e.get("optional") is not True for e in entries)


def blocked_names(hooks: Sequence[Mapping[str, Any]], later_groups: Iterable[Sequence[int]]) -> list[str]:
    """Names of the hooks in ``later_groups`` (required and optional alike), in declaration order."""
    return [str(hooks[i]["name"]) for i in sorted(i for group in later_groups for i in group)]


def declared_batch(hook: Any) -> Optional[int]:
    """The valid ``batch`` of a raw hook, ``None`` when absent or invalid (no barrier can be claimed from it)."""
    value = hook.get(BATCH_KEY) if isinstance(hook, Mapping) else None
    return value if type(value) is int and value >= 1 else None


def _first_by_name(hooks: Iterable[Any]) -> dict[str, tuple[int, Mapping[str, Any]]]:
    out: dict[str, tuple[int, Mapping[str, Any]]] = {}
    for index, hook in enumerate(hooks):
        if isinstance(hook, Mapping) and str(hook.get("name") or "").strip():
            out.setdefault(str(hook["name"]).strip(), (index, hook))
    return out


def lost_batch_prerequisites(base_hooks: Iterable[Any], live_hooks: Iterable[Any]) -> list[tuple[str, str]]:
    """``(prerequisite, hook)`` pairs, one per affected live hook in base order: every hook retained by name that the
    base made wait for a required hook in a strictly earlier batch, where that prerequisite is now removed,
    optional, unbatched or no longer strictly earlier. Only a required predecessor is a barrier; adding barriers or
    moving a prerequisite while it still precedes each former successor costs nothing. Runs in O(n log n): each
    hook checks only the worst predecessor of a prefix, never a materialized pairwise graph."""
    base, live = _first_by_name(base_hooks), {name: hook for name, (_, hook) in _first_by_name(live_hooks).items()}
    prereqs: list[tuple[int, int, float, str]] = []  # (base batch, base index, live batch or inf, name)
    for name, (index, hook) in base.items():
        number, now = declared_batch(hook), live.get(name)
        if number is None or hook.get("optional", False) is not False:
            continue
        gates = now is not None and now.get("optional", False) is False and declared_batch(now) is not None
        prereqs.append((number, index, float(declared_batch(now) or 0) if gates else float("inf"), name))
    prereqs.sort()
    worst: list[tuple[float, int, str]] = []  # prefix maxima of (live batch, -base index, name)
    for _, index, key, name in prereqs:
        worst.append(max(worst[-1], (key, -index, name)) if worst else (key, -index, name))
    starts = [p[0] for p in prereqs]
    out: list[tuple[str, str]] = []
    for name, (_, hook) in base.items():
        number, current = declared_batch(hook), live.get(name)
        count = bisect_left(starts, number) if number is not None and current is not None else 0
        if count and worst[count - 1][0] >= (declared_batch(current) or float("-inf")):
            out.append((worst[count - 1][2], name))
    return out
