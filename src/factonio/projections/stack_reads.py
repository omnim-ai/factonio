"""Thin shell of a Queued Unit's ``stack_parent`` reason (`dependencies.stack_candidates` decides, `stack_at` clocks).

`gather` runs inside one `/v2` Workstream projection and reads nothing new: each Workstream's stamped stack parent
targets (`card_repos.stack_parent_targets`), whether it serves each one (one of its own `change_gate_targets`, at that
target's head) and the gate observations of those it serves from its own `metrics.thread_cards` read. A parent it
does not serve proves nothing, so no other Workstream's evidence and no extra gate read is ever used. `clock` runs
per request: one batched landing read (`trail.merged_prs_from_trail` semantics, by Repository and number on any
Workstream) and the clock, so a warm, scoped or restored view drops the stack fact once its parent lands or its
observation falls due. No forge request and no board read beyond the Workstream's own projection.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from typing import Any, Iterable, Optional, Sequence

from .. import trail
from ..metrics.card_repos import registered_repo_aliases, registry_snapshot, stack_parent_targets
from ..repos.forge import change_url
from . import ci_freshness, dependencies
from .watermark import open_trail

Targets = dict[str, dict[str, Any]]
_PROBE = "\0stack-parents"  # no Decision Trail row names it: only the parents' own (repo, number) match


def _key(target: Mapping[str, Any]) -> tuple[str, str, Any]:
    """A Change's canonical identity ``(forge, lowercase owner/repo, number)``."""
    return str(target.get("forge") or ""), str(target.get("repo") or "").strip().lower(), target.get("change_id")


def _members(stamps: Mapping[str, Any]) -> dict[tuple[str, Any], set[str]]:
    """The Builds stamped on each ``(lowercase repo or slug as stamped, number)``, indexed in one pass."""
    out: dict[tuple[str, Any], set[str]] = {}
    for cid, s in stamps.items():
        if isinstance(s, Mapping):
            out.setdefault((str(s.get("repo") or "").lower(), s.get("number")), set()).add(cid)
    return out


def gather(by_ws: Mapping[Any, Sequence[Mapping[str, Any]]], result: Mapping[str, Any],
           own: Mapping[str, Sequence[Mapping[str, Any]]], registry: Mapping[str, Any],
           builds: Mapping[str, Sequence[Mapping[str, Any]]]
           ) -> tuple[dict[str, Targets], dict[str, list[Mapping[str, Any]]]]:
    """``(stack targets, their gate observations)`` per Workstream of ``by_ws`` (its cards): ``builds`` holds each
    Workstream's `card_memo.build_stamps` (the only stack stamps), ``own`` its `change_gate_targets` and ``result``
    the `metrics.thread_cards` read (its ``change_gates``). A target is ``served`` when it is one of ``own``, at that
    target's ``head_sha``; ``stacked`` is the one shared, immutable set of the Builds stamped on it (never its owner),
    built once per distinct parent from a one-pass index of the stamps, and its observations are the Workstream's
    own read of it."""
    targets: dict[str, Targets] = {}
    gates: dict[str, list[Mapping[str, Any]]] = {}
    for ws, cards in by_ws.items():
        stamps = {str(b.get("id")): b.get("stack_parent") for b in builds.get(str(ws), ())}
        mine = {_key(o): o.get("head_sha") for o in own.get(str(ws), ())}
        index, parents = _members(stamps), dict[tuple[str, str, Any], dict[str, Any]]()
        found: Targets = {}
        for cid, t in stack_parent_targets(cards, stamps, registry).items():
            key = _key(t)
            if key not in parents:
                names = {(str(t[k]).lower(), t["change_id"]) for k in ("repo", "repo_slug")}
                parents[key] = {"url": change_url(registry.get(t["entry"]), t["change_id"]), "served": key in mine,
                                "head_sha": mine.get(key), "stacked": frozenset().union(*(index.get(n, ()) for n in names))}
            found[cid] = {**t, **parents[key]}
        targets[str(ws)] = found
        here = {key for key, p in parents.items() if p["served"]}
        gates[str(ws)] = [g for g in ((result.get("workstreams") or {}).get(ws) or {}).get("change_gates") or ()
                          if isinstance(g, Mapping) and _key(g) in here]
    return targets, gates


def recorded(snapshot: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """Every card of one Workstream's closure ``snapshot`` -> the handoffs its runs recorded (`card_memo.handoffs`)."""
    return {str(c.get("id")): c.get("handoffs") for c in (snapshot or {}).get("cards") or ()}


def landed(changes: Iterable[tuple[str, int]]) -> Optional[frozenset[tuple[str, int]]]:
    """The lowercase ``(repo, number)`` of ``changes`` a governing non-superseded landing settles, read once; an absent
    `trail.db` lands nothing; ``None`` (doubt) when it or the registry is unreadable. A repo-less landing row of a
    wanted number settles every wanted Change with that number (fail closed)."""
    wanted = sorted(set(changes))
    if not wanted:
        return frozenset()
    registry = registry_snapshot()[0]
    if registry is None:
        return None
    try:
        with open_trail() as conn:
            if conn is None:
                return frozenset()
            rows = trail.merged_prs_from_trail([_PROBE], card_prs_by_workstream={_PROBE: wanted},
                                               repo_aliases=registered_repo_aliases(registry), conn=conn)[_PROBE]
    except (OSError, sqlite3.Error):
        return None
    hit = {(str(r["repo"]).lower(), r["number"]) for r in rows if r.get("repo")}
    numbers = {r["number"] for r in rows if not r.get("repo")}
    return frozenset(c for c in wanted if c in hit or c[1] in numbers)


def clock(views: Iterable[Any], now_ms: int) -> dict[str, dict[str, dict[str, Any]]]:
    """Each view's Workstream -> served key -> its `dependencies.stack_at` reason at ``now_ms`` (one landing read for
    the whole request; every other input is the view's own, so the views read together never change one another's
    result)."""
    found = {view[0]["workstream"]: view[1].get("stack_parent") for view in views if isinstance(view[1], Mapping)}
    cands = [c for cs in found.values() if isinstance(cs, Mapping) for c in cs.values()]
    settled = landed({(str(c["change"][0]), c["change"][1]) for c in cands})
    return {ws: dependencies.stack_at(cs, now_ms, settled) for ws, cs in found.items()}


def clocked(view: Any, payload: Mapping[str, Any]) -> dict[str, Any]:
    """``payload`` (one view's detail) with its proven stack reasons at the Dashboard's clock now."""
    return dependencies.apply_stack(payload, clock([view], ci_freshness.now_ms()).get(payload["workstream"], {}))


def page_key(stacks: Mapping[str, Any]) -> str:
    """A digest of one list read's served stack reasons (part of its rendered-page memo key)."""
    return json.dumps(stacks, sort_keys=True)
