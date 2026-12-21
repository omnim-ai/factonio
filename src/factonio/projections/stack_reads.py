"""Thin shell of a Queued Unit's ``stack_parent`` reason (`dependencies.stack_candidates` decides, `stack_at` clocks).

`gather` runs inside one `/v2` Workstream projection: each Workstream's stamped stack parent targets
(`card_repos.stack_parent_targets`) and their stored gate observations, reusing the ones the Workstream already read
and batch-reading the rest **for display only** (never a refresh, action, attention or closure input); those extra
targets join the view's read set, so a parent gate write re-keys it. A parent the Workstream serves (one of its
`change_gate_targets`) is clocked at that served target head; any other parent is external. `clock` runs per
request: one batched landing read (`trail.merged_prs_from_trail` semantics, by Repository and number on any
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


def _stacked_on(target: Mapping[str, Any], stamps: Mapping[str, Any]) -> list[str]:
    """The Builds whose stack stamp names ``target`` (by its repo or slug and number): stacked on it, never its
    owner, even while a still-running one's card is served on that Change."""
    names = {str(target["repo"]).lower(), str(target["repo_slug"]).lower()}
    return sorted(cid for cid, s in stamps.items() if isinstance(s, Mapping) and s.get("number") == target["change_id"]
                  and str(s.get("repo") or "").lower() in names)


def gather(by_ws: Mapping[Any, Sequence[Mapping[str, Any]]], result: Mapping[str, Any],
           own: Mapping[str, Sequence[Mapping[str, Any]]], registry: Mapping[str, Any],
           builds: Mapping[str, Sequence[Mapping[str, Any]]]
           ) -> tuple[dict[str, Targets], dict[str, list[Mapping[str, Any]]], dict[str, tuple[dict[str, Any], ...]]]:
    """``(stack targets, their gate observations, extra read targets)`` per Workstream of ``by_ws`` (its cards):
    ``builds`` holds each Workstream's `card_memo.build_stamps` (the only stack stamps), ``own`` its
    `change_gate_targets` and ``result`` the `metrics.thread_cards` read (its ``change_gates``). A target the
    Workstream serves (one of ``own``) is ``served`` at that target's ``head_sha``; any other is external
    (``served`` false, no head); ``stacked`` lists the Builds stamped on it (`_stacked_on`). Each Change is observed from exactly one source per Workstream (its own read, else
    one batched read of every Workstream's missing parents), so the batch a view is projected in never changes its
    evidence."""
    served = {str(ws): {_key(o): o.get("head_sha") for o in ts} for ws, ts in own.items()}
    targets: dict[str, Targets] = {}
    for ws, cards in by_ws.items():
        stamps, mine = {str(b.get("id")): b.get("stack_parent") for b in builds.get(str(ws), ())}, served.get(str(ws), {})
        targets[str(ws)] = {cid: {**t, "url": change_url(registry.get(t["entry"]), t["change_id"]),
                                  "served": _key(t) in mine, "head_sha": mine.get(_key(t)), "stacked": _stacked_on(t, stamps)}
                            for cid, t in stack_parent_targets(cards, stamps, registry).items()}
    extra = {ws: tuple({_key(t): {k: t[k] for k in ("forge", "repo", "repo_slug", "change_id")} | {"head_sha": None}
                        for t in ts.values() if not t["served"]}.values()) for ws, ts in targets.items()}
    batch = {_key(t): t for ts in extra.values() for t in ts}
    read = trail.read_gate_snapshots_for_targets(batch.values()) if batch else []
    meta, gates = result.get("workstreams") or {}, dict[str, list[Mapping[str, Any]]]()
    for ws, ts in targets.items():
        here = {_key(t) for t in ts.values() if t["served"]}
        away = {_key(t) for t in ts.values()} - here
        gates[ws] = [*(g for g in (meta.get(ws) or {}).get("change_gates") or () if isinstance(g, Mapping) and _key(g) in here),
                     *(g for g in read if isinstance(g, Mapping) and _key(g) in away)]
    return targets, gates, extra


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
