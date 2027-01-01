"""Pure accounting of one run's required hooks: what was required, what finished and what that proves.

`tally_hooks` reconciles a required inventory with the recorded results. Public labels may collide once names are
suppressed, so a result is credited by its label and kind, and an association the evidence does not settle earns only
what holds under every reading. Older writers left a required hook without a ``kind`` out of the inventory but kept
its result, so a result no declared hook can account for proves one more requirement. `formal_outcome` decides
the Formal status of hooks whose individual states are known.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from .vocabulary import HOLDOUT_REDACTED, HOOK_KINDS, REDACTED_PATH, contains_holdout_reference, fold_text, is_public_hook_name

FORMAL_KIND = "formal_spec"
Slot = tuple[Optional[str], bool]  # (kind, optional) of one declared hook
Outcome = tuple[Optional[str], bool]  # (kind, passed) of one recorded result


def hook_label(name: Any) -> Optional[str]:
    """The public label of a hook ``name``: itself, `HOLDOUT_REDACTED` for a restricted one, ``None`` for a path-like
    or unprintable one, also once folded as public text is (its row is withheld, its contribution still counts)."""
    if name == REDACTED_PATH or not (is_public_hook_name(name) and is_public_hook_name(fold_text(name).strip())):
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
    required: bool  # certainly one of the declared required hooks: within their number, its kind not contradicted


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
    return name.strip() if isinstance(name, str) else None


def _certain(target: int, others: int, hits: int, misses: int) -> int:
    """How many of ``target`` slots certainly got a hit when ``hits`` + ``misses`` results fill distinct slots among
    ``target`` + ``others``."""
    return max(0, min(hits - others, target - misses))


def _omitted(held: Counter[Slot], outcomes: Sequence[Outcome]) -> Counter[Slot]:
    """The required hooks missing from the inventory: one per result of a distinct hook beyond the ``held`` slots,
    typed when only its kind is short of them."""
    added: Counter[Slot] = Counter()
    if all(kind is not None for kind, _ in held):
        for kind, count in Counter(kind for kind, _ in outcomes if kind is not None).items():
            added[(kind, False)] = max(0, count - held[(kind, False)] - held[(kind, True)])
    added[(None, False)] = max(0, len(outcomes) - sum(held.values()) - sum(added.values()))
    return +added


def _one_hook(outcomes: Sequence[Outcome]) -> Outcome:
    """The outcome of the one hook behind every result of a public name: passed only when none failed."""
    kinds = {kind for kind, _ in outcomes if kind is not None}
    return next(iter(kinds)) if len(kinds) == 1 else None, all(ok for _, ok in outcomes)


def _declared_once(declared: Counter[Slot], outcomes: Sequence[Outcome]) -> Sequence[Outcome]:
    """``outcomes`` as distinct hooks: every result of a public name declared once is that hook's (`_one_hook`), of
    the declared kind unless all of them contradict it."""
    if len(outcomes) < 2 or sum(declared.values()) != 1:
        return outcomes
    (declared_kind, _), = +declared
    kind = next((k for k, _ in outcomes if k in (None, declared_kind)), outcomes[0][0])
    return [(kind, _one_hook(outcomes)[1])]


class _Group:
    """The declared hooks and the results sharing one label: typed results settle their kind first, the rest are
    credited against the slots still open."""

    def __init__(self, declared: Counter[Slot], outcomes: Sequence[Outcome], distinct: bool) -> None:
        """``distinct``: every result is another hook, so those beyond ``declared`` were omitted (`_omitted`)."""
        self.declared = sum(declared.values())
        outcomes = outcomes if distinct else _declared_once(declared, outcomes)
        self.omitted: Counter[Slot] = _omitted(declared, outcomes) if distinct else Counter()
        self.slots = slots = declared + self.omitted
        self.required = sum(n for (_, optional), n in slots.items() if not optional)
        self.formal = slots[(FORMAL_KIND, False)]
        self.open = Counter(slots)
        self.passed = self.harness = self.formal_failed = self.formal_possible = self.untyped = 0
        kinds = {kind for kind, _ in slots}
        for kind in sorted({k for k, _ in outcomes if k is not None and k in kinds}):
            self._settle(kind, [ok for k, ok in outcomes if k == kind])
        loose = [ok for kind, ok in outcomes if kind is None or (kind not in kinds and None in kinds)]
        self._credit_loose(loose)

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
        self.untyped = _certain(harness, slots - harness, passes, fails)
        self.harness += self.untyped
        self.formal_failed += _certain(formal, slots - formal, fails, passes)
        self.formal_possible += min(formal, passes)

    def row(self, kind: Optional[str], position: int) -> ResultRow:
        optional = {slot[1] for slot in self.slots if kind is None or slot[0] in (None, kind)}
        required = position < self.declared and optional == {False}
        open_kinds = {k for (k, _), n in self.open.items() if n > 0}
        if kind is None and len(open_kinds) == 1:
            kind = next(iter(open_kinds))
        same = [slot for slot in self.slots if slot[0] == kind] or list(self.slots)
        return ResultRow(kind, bool(same) and all(optional for _, optional in same),
                         position >= max(1, self.declared), required)


def _overlap(nameless: Counter[Slot], omitted: Counter[Slot]) -> tuple[int, int, int]:
    """How many ``nameless`` requirements the ``omitted`` hooks already count, how many of those as Formal both times,
    and how many of the rest may be Formal (their result can only be an untyped one). A typed hook meets a requirement
    of its own kind or of an unknown one, an untyped hook any."""
    left = Counter(nameless)
    formal = 0
    for (kind, _), count in omitted.items():
        if kind is not None:
            same = min(count, left[(kind, False)])
            left[(kind, False)] -= same
            left[(None, False)] -= min(count - same, left[(None, False)])
            formal += same if kind == FORMAL_KIND else 0
    unmet = sum(left.values())
    return (sum(nameless.values()) - unmet + min(omitted[(None, False)], unmet), formal,
            left[(FORMAL_KIND, False)] + left[(None, False)])


def tally_hooks(required_hooks: Any, hook_results: Any) -> HookTally:
    """The `HookTally` of recorded ``hook_results`` (required hooks only) against the ``required_hooks`` inventory,
    matched by unpadded name (the oldest writers kept the padding in the inventory only). Totals are the inventory's, so
    unstarted and withheld hooks count, plus the hooks it omits (`_omitted`): a public name is one hook however often it
    is repeated, a withheld label one per result. Later writers withheld a padded name, so an omitted hook may be a
    withheld requirement: it keeps its outcome and that requirement is counted once (`_overlap`). Without an inventory
    (older evidence) each result is its own requirement. A result that contradicts its declared kind is never credited,
    and an untyped one that may be Formal never earns Harness credit."""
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
    none: Counter[Slot] = Counter()
    # A nameless requirement is no evidence of which result is its own, so none is matched to it here.
    groups = {name: _Group(slots.get(name, none), outcomes.get(name, ()) if name is not None else (),
                           name == HOLDOUT_REDACTED) for name in {HOLDOUT_REDACTED: None, **slots, **outcomes}}
    unlisted = _Group(none, [*outcomes.get(None, ()), *(
        _one_hook(found) for name, found in outcomes.items()
        if name not in slots and name not in (None, HOLDOUT_REDACTED))], True)
    counted = [*groups.values(), unlisted]
    nameless = Counter({slot: n for slot, n in slots.get(None, none).items() if not slot[1]})
    twice, formal_twice, maybe_formal = _overlap(nameless, groups[HOLDOUT_REDACTED].omitted + unlisted.omitted)
    doubtful = min(maybe_formal, groups[HOLDOUT_REDACTED].untyped + unlisted.untyped)
    total = sum(g.required for g in counted) - twice
    formal = sum(g.formal for g in counted) - formal_twice
    return HookTally(
        passed=sum(g.passed for g in counted), total=total,
        harness_passed=sum(g.harness for g in counted) - doubtful, harness_total=total - formal,
        formal_failed=any(g.formal_failed for g in counted),
        formal_unproven=sum(g.formal_possible for g in counted) + doubtful < formal,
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
