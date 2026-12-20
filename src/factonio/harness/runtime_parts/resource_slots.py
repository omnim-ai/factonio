"""The pure decision core of shared host resource slots (no I/O): given the owner's capacities and the live rows of
`resource_store` (requests in FIFO ``id`` order, one row per held label), decide a hold's admission and labels or why
it waits, whether waits form a cycle of nested holds, which holds an owner edit displaces, and the served board.

A hold is one hook run's whole claim (one request row per resource). It starts only with every claimed slot at once,
so no hold ever keeps a partial allocation. Per resource the queue is FIFO among feasible holds: a hold waits while an
earlier feasible hold still waits for that resource, even when that leaves slots idle. A hold the host cannot serve
(capacities unreadable, a resource it does not configure, or a claim above its capacity) waits with a reason and is
skipped by the holds behind it, and so is a hold whose slots are free but which waits for the host hook lock
(``lock_wait``: it takes slots and lock together, so it never holds a slot while waiting for the lock and must not
hold up a hook that runs inside the lock holder). A label removed from capacity stays held until its hold ends and still counts toward
the new limit (``retiring``).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence

Capacities = Mapping[str, tuple[str, ...]]
Row = Mapping[str, Any]


@dataclass(frozen=True)
class Wait:
    """Why one claimed resource is not granted yet (`wait_message` renders it)."""

    resource: str
    needed: int
    labels: Optional[tuple[str, ...]]  # the configured labels; None when unconfigured
    config_ok: bool = True
    ahead: int = 0
    free: int = 0
    retiring: int = 0


@dataclass(frozen=True)
class Admission:
    """A hold's decision: ``labels`` per resource when it may start now, else every blocking ``waits`` entry."""

    labels: Optional[dict[str, tuple[str, ...]]] = None
    waits: tuple[Wait, ...] = ()


@dataclass
class _Hold:
    """One hold in the live rows: what it waits for and holds per resource, the holds it runs within, first row id."""

    first: int
    hook: str
    repo: str
    within: frozenset[str]
    lock_wait: bool = False
    wants: dict[str, tuple[int, int]] = field(default_factory=dict)  # resource -> (request id, needed), waiting only
    held: Counter[str] = field(default_factory=Counter)


def holds(rows: Sequence[Row]) -> dict[str, _Hold]:
    """The holds of ``rows`` keyed by hold id, in FIFO order of their first request."""
    out: dict[str, _Hold] = {}
    for r in sorted(rows, key=lambda r: int(r["id"])):
        h = out.setdefault(str(r["hold"]), _Hold(int(r["id"]), str(r["hook"]), str(r["repo"]),
                                                 frozenset(x for x in str(r["within"] or "").split(",") if x),
                                                 bool(r.get("lock_wait"))))
        if r["acquired_at"] is None:
            h.wants[str(r["resource"])] = (int(r["id"]), int(r["needed"]))
        elif r.get("label") is not None:
            h.held[str(r["resource"])] += 1
    return out


def _infeasible(wants: Mapping[str, tuple[int, int]], capacities: Optional[Capacities]) -> list[str]:
    """The resources of ``wants`` this host cannot serve at all right now (the owner must change a setting)."""
    if capacities is None:
        return sorted(wants)
    return [r for r, (_, needed) in sorted(wants.items()) if needed > len(capacities.get(r, ()))]


def admission(rows: Sequence[Row], hold: str, capacities: Optional[Capacities]) -> Admission:
    """Whether ``hold`` (waiting in ``rows``) may take its slots now, and which; ``capacities`` is None when the owner's
    settings are unreadable or invalid."""
    table = holds(rows)
    me = table[hold]
    blocked = _infeasible(me.wants, capacities)
    if capacities is None or blocked:
        return Admission(waits=tuple(Wait(r, me.wants[r][1], None if capacities is None else capacities.get(r),
                                          capacities is not None) for r in blocked))
    feasible = {k for k, h in table.items() if h.wants and not h.lock_wait and not _infeasible(h.wants, capacities)}
    taken: dict[str, set[str]] = {}
    for r in rows:
        if r["acquired_at"] is not None and r.get("label") is not None:
            taken.setdefault(str(r["resource"]), set()).add(str(r["label"]))
    granted: dict[str, tuple[str, ...]] = {}
    waits: list[Wait] = []
    for resource, (request_id, needed) in sorted(me.wants.items()):
        labels = capacities[resource]
        busy = taken.get(resource, set())
        free = [label for label in labels if label not in busy][:max(0, len(labels) - len(busy))]
        ahead = sum(1 for k in feasible if k != hold and resource in table[k].wants
                    and table[k].wants[resource][0] < request_id)
        if ahead or len(free) < needed:
            waits.append(Wait(resource, needed, labels, True, ahead, len(free), len(busy - set(labels))))
        else:
            granted[resource] = tuple(free[:needed])
    return Admission(waits=tuple(waits)) if waits else Admission(labels=granted)


def _slots_word(n: int) -> str:
    return f"{n} slot" if n == 1 else f"{n} slots"


def wait_message(wait: Wait) -> str:
    """Why a hook is not running yet and, for a claim the host can't meet, which setting the owner changes."""
    prefix = f"Waiting for {wait.resource} resource: "
    if not wait.config_ok:
        return prefix + "this host's settings.resources is invalid; fix the root config.yaml"
    if wait.labels is None:
        return prefix + f"this host doesn't configure it; add settings.resources.{wait.resource}"
    if wait.needed > len(wait.labels):
        return (prefix + f"needs {_slots_word(wait.needed)} but this host has {len(wait.labels)}; "
                f"raise settings.resources.{wait.resource}")
    if wait.ahead:
        return prefix + f"{wait.ahead} ahead in the queue"
    if wait.retiring:
        return prefix + (f"{wait.retiring} removed {'slot is' if wait.retiring == 1 else 'slots are'} still in use; "
                         "it frees up as those hooks end")
    if wait.free == 0:
        return prefix + f"all {_slots_word(len(wait.labels))} in use"
    return prefix + f"{wait.free} of {_slots_word(len(wait.labels))} free, needs {wait.needed}"


def _could_start(key: str, table: Mapping[str, _Hold], done: set[str], held: Counter[str],
                 capacities: Capacities) -> bool:
    wants = table[key].wants
    if not wants or _infeasible(wants, capacities):
        return True  # running, or waiting for the owner to raise capacity: a wait, not a cycle
    for resource, (request_id, needed) in wants.items():
        ahead = any(k not in done and k != key and resource in h.wants and h.wants[resource][0] < request_id
                    and not h.lock_wait and not _infeasible(h.wants, capacities) for k, h in table.items())
        if ahead or len(capacities[resource]) - held[resource] < needed:
            return False
    return True


def _stuck(table: Mapping[str, _Hold], capacities: Capacities) -> set[str]:
    """Holds that can never finish, replaying the queue as if every hold that can finish did: a hold finishes once
    its wait can be met and every hold running inside its hook has finished."""
    held: Counter[str] = sum((h.held for h in table.values()), Counter())
    done: set[str] = set()
    progress = True
    while progress:
        progress = False
        for key, h in table.items():
            if key in done or any(key in o.within and k not in done for k, o in table.items()):
                continue
            if _could_start(key, table, done, held, capacities):
                done.add(key)
                held.subtract(h.held)
                progress = True
    return set(table) - done


def deadlock_victim(rows: Sequence[Row], capacities: Capacities) -> Optional[tuple[str, str]]:
    """``(hold, message)`` of the newest waiting hold whose giving up breaks a cycle of nested holds (a hook whose
    command runs a managed hook that waits for a slot the outer hook holds, directly or across runs), or ``None``
    when every hold can still finish: ordinary contention is never a cycle."""
    table = holds(rows)
    stuck = _stuck(table, capacities)
    waiting = sorted(((min(i for i, _ in table[k].wants.values()), k) for k in stuck if table[k].wants), reverse=True)
    for _, key in waiting:
        if len(_stuck({k: h for k, h in table.items() if k != key}, capacities)) < len(stuck) - 1:
            return key, _cycle_message(table, stuck)
    return None


def _cycle_message(table: Mapping[str, _Hold], stuck: set[str]) -> str:
    def part(h: _Hold) -> str:
        has = ", ".join(sorted(h.held)) or "nothing"
        wants = f" and waits for {', '.join(sorted(h.wants))}" if h.wants else " and runs a hook that waits"
        return f"{h.hook} ({h.repo}) holds {has}{wants}"
    return ("Shared resources would deadlock: " + "; ".join(part(table[k]) for k in sorted(stuck, key=lambda k: table[k].first))
            + ". This hook gave up so the others can run.")


def removed_labels(old: Capacities, new: Capacities) -> dict[str, frozenset[str]]:
    """The labels an owner edit from ``old`` to ``new`` capacity removes, per resource (``{}`` when none)."""
    out = {name: frozenset(labels) - frozenset(new.get(name, ())) for name, labels in old.items()}
    return {name: labels for name, labels in out.items() if labels}


def displaced(rows: Sequence[Row], removed: Mapping[str, frozenset[str]]) -> dict[str, dict[str, list[str]]]:
    """``{hold: {resource: labels}}`` of the holds holding a label ``removed`` takes away: an owner stop affects only
    these, never holds still draining from an earlier removal."""
    out: dict[str, dict[str, list[str]]] = {}
    for r in rows:
        label, resource = r.get("label"), str(r["resource"])
        if r["acquired_at"] is not None and label is not None and label in removed.get(resource, ()):
            out.setdefault(str(r["hold"]), {}).setdefault(resource, []).append(str(label))
    return out


def board(rows: Sequence[Row], capacities: Capacities) -> dict[str, dict[str, Any]]:
    """Per resource configured or present in one snapshot of ``rows`` (a removed resource still in use, an
    unconfigured one requested), by name: ``labels`` (configured order), ``held`` (``(label, row)``, removed labels
    after the configured ones), ``retiring`` (held labels capacity no longer has) and ``queued`` (waiting rows oldest
    first)."""
    out: dict[str, dict[str, Any]] = {}
    for name in sorted({*capacities, *(str(r["resource"]) for r in rows)}):
        labels = capacities.get(name, ())
        mine = [r for r in rows if str(r["resource"]) == name]
        held = {str(r["label"]): r for r in mine if r["acquired_at"] is not None and r.get("label") is not None}
        retiring = sorted(set(held) - set(labels))
        out[name] = {"labels": list(labels), "retiring": retiring,
                     "held": [(label, held[label]) for label in (*labels, *retiring) if label in held],
                     "queued": sorted((r for r in mine if r["acquired_at"] is None), key=lambda r: int(r["id"]))}
    return out
