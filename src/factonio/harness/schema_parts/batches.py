"""Stdlib-only schema-v5 hook keys: ordered hook batches (the one schedule policy that validation, owner approval, gate
loosening and execution share) and the duplicate-aware read of both v5 keys, ``batch`` and ``resources``.

A hook's ``batch`` is a positive JSON integer; equal numbers form one group and groups run in ascending order, each
finishing before the next is admitted. A completed required failure in a group stops every later group. Without
any ``batch`` every hook forms a single group (today's flat execution). `hooks_by_name` is the by-name matching every
committed-base comparison shares.
"""

from __future__ import annotations

from bisect import bisect_left
from typing import Any, Iterable, Mapping, Optional, Sequence


# The schema-v5 hook key (listed in `constants.HOOK_KEYS`): bound to the approval digest and compared by gate
# loosening, unlike the scheduling hint `exclusive`.
BATCH_KEY = "batch"
# The schema-v5 hook key claiming shared host slots (`foundation.validators.validate_resource_claims`): independent
# of batching, outside the approval digest; lowering a committed claim is gate loosening.
RESOURCES_KEY = "resources"
# Hook keys only a schema-v5 harness.json may declare; a verify.md hook line may declare neither.
V5_ONLY_HOOK_KEYS: tuple[str, ...] = (BATCH_KEY, RESOURCES_KEY)


def validate_batch(value: Any, label: str) -> int:
    """A real ``int`` (never ``bool``) of at least 1; ``ValueError`` naming ``label`` otherwise (a short integer is
    shown, anything else only by type, so a huge or untrusted value never reaches the message)."""
    if type(value) is not int or value < 1:
        shown = (f"a {type(value).__name__}" if type(value) is not int
                 else repr(value) if value > -10**6 else "a large negative integer")
        raise ValueError(f"{label}.batch must be a positive JSON integer (1, 2, ...); got {shown}")
    return value


class DuplicateHookKeyError(ValueError):
    """A JSON object repeats ``batch`` or ``resources``, or a ``resources`` claim repeats a resource name: a
    conflicting declaration that no reader may resolve last-wins."""


class _RepeatedKeys(dict[str, Any]):
    """A decoded JSON object that repeated a key (last value kept), so the enclosing hook can refuse it as a claim."""

    def __init__(self, pairs: list[tuple[str, Any]], repeated: list[str]) -> None:
        super().__init__(pairs)
        self.repeated = repeated


def reject_duplicate_hook_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """JSON ``object_pairs_hook``: an object repeating `V5_ONLY_HOOK_KEYS` (conflicting or equal values), or whose
    ``resources`` object repeats a name, raises `DuplicateHookKeyError`. Any other object with a repeated key decodes
    last-wins as before."""
    keys = [key for key, _ in pairs]
    for key in V5_ONLY_HOOK_KEYS:
        if keys.count(key) > 1:
            raise DuplicateHookKeyError(f"a hook declares `{key}` more than once")
    claims = dict(pairs).get(RESOURCES_KEY)
    if isinstance(claims, _RepeatedKeys):
        raise DuplicateHookKeyError(f"a hook's `{RESOURCES_KEY}` repeats resource name(s) "
                                    + ", ".join(repr(k[:64]) for k in claims.repeated))
    repeated = sorted({key for key in keys if keys.count(key) > 1})
    return _RepeatedKeys(pairs, repeated) if repeated else dict(pairs)


def batch_partition_error(hooks: Sequence[Mapping[str, Any]], *, dense: bool = True) -> Optional[str]:
    """Why validated ``hooks`` (each `batch` already a positive int) do not form a complete schedule, else ``None``:
    once any hook declares ``batch`` every hook must, and (when ``dense``, i.e. not a subset of an already validated
    plan such as its required hooks) the numbers used must be exactly 1..N without gaps. Work is bounded by the hook
    count, never by a declared number."""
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
                    f"{expected - 1}, but no hook declares batch {expected} ({len(hooks)} hook(s) can use at most "
                    f"batches 1..{len(hooks)})")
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


def hooks_by_name(hooks: Iterable[Any]) -> dict[str, Mapping[str, Any]]:
    """Each named raw hook of ``hooks`` by its stripped ``name``, first declaration wins, in declaration order
    (gate comparisons match committed and live hooks by name; non-mappings and blank names are skipped)."""
    out: dict[str, Mapping[str, Any]] = {}
    for hook in hooks:
        name = str(hook.get("name") or "").strip() if isinstance(hook, Mapping) else ""
        if name:
            out.setdefault(name, hook)
    return out


def lost_batch_prerequisites(base_hooks: Iterable[Any], live_hooks: Iterable[Any]) -> list[tuple[str, str]]:
    """``(prerequisite, hook)`` pairs, one per affected live hook in base order: every hook retained by name that the
    base made wait for a required hook in a strictly earlier batch, where that prerequisite is now removed,
    optional, unbatched or no longer strictly earlier. Only a required predecessor is a barrier; adding barriers or
    moving a prerequisite while it still precedes each former successor costs nothing. Runs in O(n log n): each
    hook checks only the worst predecessor of a prefix, never a materialized pairwise graph. Batch numbers stay
    integers (``(0, batch)``; ``(1, 0)`` = no longer gating, ``(-1, 0)`` = unbatched successor), so an unvalidated
    huge number never overflows."""
    base, live = hooks_by_name(base_hooks), hooks_by_name(live_hooks)
    prereqs: list[tuple[int, int, tuple[int, int], str]] = []  # (base batch, base position, live key, name)
    for index, (name, hook) in enumerate(base.items()):
        number, now = declared_batch(hook), live.get(name)
        if number is None or hook.get("optional", False) is not False:
            continue
        live_number = declared_batch(now) if now is not None and now.get("optional", False) is False else None
        prereqs.append((number, index, (1, 0) if live_number is None else (0, live_number), name))
    prereqs.sort()
    worst: list[tuple[tuple[int, int], int, str]] = []  # prefix maxima of (live key, -base position, name)
    for _, index, key, name in prereqs:
        worst.append(max(worst[-1], (key, -index, name)) if worst else (key, -index, name))
    starts = [p[0] for p in prereqs]
    out: list[tuple[str, str]] = []
    for name, hook in base.items():
        number, current = declared_batch(hook), live.get(name)
        count = bisect_left(starts, number) if number is not None and current is not None else 0
        now_number = declared_batch(current)
        if count and worst[count - 1][0] >= ((-1, 0) if now_number is None else (0, now_number)):
            out.append((worst[count - 1][2], name))
    return out
