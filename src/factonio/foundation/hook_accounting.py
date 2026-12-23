"""Pure accounting of one run's required hooks: what was required, what finished and what that proves.

`tally_hooks` reconciles a required inventory with the recorded results. Public labels may collide once names are
suppressed, so a result is credited by its label and kind, and an association the evidence does not settle earns only
what holds under every reading. `formal_outcome` decides the Formal status of hooks whose individual states are known.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from .vocabulary import HOLDOUT_REDACTED, HOOK_KINDS, contains_holdout_reference, is_public_hook_name

FORMAL_KIND = "formal_spec"
Slot = tuple[Optional[str], bool]  # (kind, optional) of one declared hook
Outcome = tuple[Optional[str], bool]  # (kind, passed) of one recorded result


def hook_label(name: Any) -> Optional[str]:
    """The public label of a hook ``name``: itself, `HOLDOUT_REDACTED` for a restricted one, ``None`` for a path-like
    or unprintable one (its row is withheld, its contribution still counts)."""
    if not is_public_hook_name(name):
        return None
    return HOLDOUT_REDACTED if contains_holdout_reference(name) else str(name)


def hook_kind(entry: Mapping[str, Any]) -> Optional[str]:
    kind = entry.get("kind")
    return kind if isinstance(kind, str) and kind in HOOK_KINDS else None


def formal_outcome(hooks: Iterable[tuple[bool, Optional[str]]]) -> str:
    """The Formal status of ``(optional, state)`` hooks (``pass`` / ``fail`` / ``skipped``; any other state is
    unfinished). Required hooks decide: a failure, then unfinished work (``pending``), then a skip. Optional ones never
    fail it: without a required hook it passes only when every optional one did."""
    declared = list(hooks)
    states = [state for optional, state in declared if not optional]
    if not states:
        return "pass" if declared and all(state == "pass" for _, state in declared) else "skipped"
    if "fail" in states:
        return "fail"
    if any(state not in ("pass", "skipped") for state in states):
        return "pending"
    return "skipped" if "skipped" in states else "pass"


class ResultRow(NamedTuple):
    kind: Optional[str]  # its own or the only one its label can have, else ``None``
    optional: bool  # every declared hook it can be is optional
    repeated: bool  # beyond the declared hooks of its label


class HookTally(NamedTuple):
    passed: int  # required hooks, Formal included
    total: int
    harness_passed: int  # required hooks except Formal
    harness_total: int
    formal_failed: bool  # a required Formal hook certainly failed
    formal_unproven: bool  # the recorded results cannot cover every required Formal hook with a pass
    rows: tuple[ResultRow, ...]  # one per result, in order


def _entries(raw: Any) -> list[Mapping[str, Any]]:
    """``raw``'s entries, a malformed one as an unknown hook."""
    return [e if isinstance(e, Mapping) else {} for e in raw] if isinstance(raw, (list, tuple)) else []


def _name(entry: Mapping[str, Any]) -> Optional[str]:
    name = entry.get("name")
    return name if isinstance(name, str) else None


def _certain(target: int, others: int, hits: int, misses: int) -> int:
    """How many of ``target`` slots certainly got a hit when ``hits`` + ``misses`` results fill distinct slots among
    ``target`` + ``others``."""
    return max(0, min(hits - others, target - misses))


class _Group:
    """The declared hooks and the results sharing one label: typed results settle their kind first, the rest are
    credited against the slots still open."""

    def __init__(self, slots: Counter[Slot], outcomes: Sequence[Outcome]) -> None:
        self.slots = slots
        self.open = Counter(slots)
        self.passed = self.harness = self.formal_failed = self.formal_possible = 0
        kinds = {kind for kind, _ in slots}
        for kind in sorted({k for k, _ in outcomes if k is not None and k in kinds}):
            self._settle(kind, [ok for k, ok in outcomes if k == kind])
        self._credit_loose([ok for kind, ok in outcomes if kind is None or (kind not in kinds and None in kinds)])

    def _settle(self, kind: str, oks: Sequence[bool]) -> None:
        required, optional = self.slots[(kind, False)], self.slots[(kind, True)]
        passes, fails = sum(oks), len(oks) - sum(oks)
        proven = _certain(required, optional, passes, fails)
        self.passed += proven
        if kind == FORMAL_KIND:
            self.formal_possible += min(required, passes)
            self.formal_failed += _certain(required, optional, fails, passes)
        else:
            self.harness += proven
        left = max(0, required + optional - len(oks))
        self.open[(kind, True)] = min(optional, left)
        self.open[(kind, False)] = left - min(optional, left)

    def _credit_loose(self, oks: Sequence[bool]) -> None:
        passes, fails = sum(oks), len(oks) - sum(oks)
        slots = sum(self.open.values())
        required = sum(n for (_, optional), n in self.open.items() if not optional)
        formal = self.open[(FORMAL_KIND, False)]
        harness = required - formal
        self.passed += _certain(required, slots - required, passes, fails)
        self.harness += _certain(harness, slots - harness, passes, fails)
        self.formal_failed += _certain(formal, slots - formal, fails, passes)
        self.formal_possible += min(formal, passes)

    def row(self, kind: Optional[str], position: int) -> ResultRow:
        open_kinds = {k for (k, _), n in self.open.items() if n > 0}
        if kind is None and len(open_kinds) == 1:
            kind = next(iter(open_kinds))
        same = [slot for slot in self.slots if slot[0] == kind] or list(self.slots)
        return ResultRow(kind, bool(same) and all(optional for _, optional in same),
                         position >= max(1, sum(self.slots.values())))


def tally_hooks(required_hooks: Any, hook_results: Any) -> HookTally:
    """The `HookTally` of recorded ``hook_results`` against the ``required_hooks`` inventory. Totals are the
    inventory's, so unstarted and withheld hooks count; without one (older evidence) each result is its own
    requirement. A result that matches no requirement, or that another reading would give to an optional hook or
    another kind, is never credited there."""
    results = _entries(hook_results)
    inventory = _entries(required_hooks) or results
    slots: dict[Optional[str], Counter[Slot]] = {}
    for hook in inventory:
        slots.setdefault(_name(hook), Counter())[(hook_kind(hook), hook.get("optional") is True)] += 1
    outcomes: dict[Optional[str], list[Outcome]] = {}
    places: list[int] = []  # each result's position among those of its label
    for result in results:
        found = outcomes.setdefault(_name(result), [])
        places.append(len(found))
        found.append((hook_kind(result), result.get("ok") is True))
    groups = {name: _Group(slots.get(name, Counter()), outcomes.get(name, ())) for name in {**slots, **outcomes}}
    required = [hook_kind(hook) for hook in inventory if hook.get("optional") is not True]
    formal = required.count(FORMAL_KIND)
    return HookTally(
        passed=sum(g.passed for g in groups.values()), total=len(required),
        harness_passed=sum(g.harness for g in groups.values()), harness_total=len(required) - formal,
        formal_failed=any(g.formal_failed for g in groups.values()),
        formal_unproven=sum(g.formal_possible for g in groups.values()) < formal,
        rows=tuple(groups[_name(r)].row(hook_kind(r), at) for r, at in zip(results, places, strict=True)))


def recorded_formal(status: Optional[str], tally: HookTally) -> Optional[str]:
    """A receipt's explicit Formal ``status``, kept unless its own execution evidence contests it: a required Formal
    hook that failed reads ``fail``, and a pass its recorded results cannot cover is unknown (``None``). A receipt
    that recorded no result contests nothing."""
    if status not in ("pass", "skipped"):
        return status
    if tally.formal_failed:
        return "fail"
    return None if status == "pass" and tally.rows and tally.formal_unproven else status
