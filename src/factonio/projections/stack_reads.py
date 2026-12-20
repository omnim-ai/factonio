"""Thin shell of a Queued Unit's ``stack_parent`` reason (`dependencies.stack_candidates` decides, `stack_at` clocks).

`gather` runs inside one `/v2` Workstream projection: each Workstream's stamped stack parent targets
(`card_repos.stack_parent_targets`) and their stored gate observations, reusing the ones the Workstream already read
and batch-reading the rest **for display only** (never a refresh, action, attention or closure input); those extra
targets join the view's read set, so a parent gate write re-keys it. `clock` runs per request: one batched landing
read (`trail.merged_prs_from_trail` semantics, by Repository and number on any Workstream) and the clock, so a warm,
scoped or restored view drops the stack fact once its parent lands or its observation falls due. No forge request.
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


def _key(target: Mapping[str, Any]) -> tuple[str, Any]:
    return str(target.get("repo_slug") or "").lower(), target.get("change_id")


def gather(by_ws: Mapping[Any, Sequence[Mapping[str, Any]]], result: Mapping[str, Any],
           own: Mapping[str, Sequence[Mapping[str, Any]]], registry: Mapping[str, Any]
           ) -> tuple[dict[str, Targets], dict[str, list[Mapping[str, Any]]], dict[str, tuple[dict[str, Any], ...]]]:
    """``(stack targets, their gate observations, extra read targets)`` per Workstream of ``by_ws`` (its cards):
    ``own`` holds each Workstream's `change_gate_targets` (whose heads pin a parent's deadline), ``result`` the
    `metrics.thread_cards` read (its ``change_gates``)."""
    targets: dict[str, Targets] = {}
    for ws, cards in by_ws.items():
        heads = {_key(t): t.get("head_sha") for t in own.get(ws, ())}
        targets[str(ws)] = {cid: {**t, "head_sha": heads.get(_key(t)), "url": change_url(registry.get(t["entry"]),
                                                                                        t["change_id"])}
                            for cid, t in stack_parent_targets(cards, registry).items()}
    extra = {ws: tuple({_key(t): {k: t[k] for k in ("forge", "repo", "repo_slug", "change_id", "head_sha")}
                        for t in ts.values() if _key(t) not in {_key(o) for o in own.get(ws, ())}}.values())
             for ws, ts in targets.items()}
    batch = {_key(t): t for ts in extra.values() for t in ts}
    read = trail.read_gate_snapshots_for_targets(batch.values()) if batch else []
    meta = result.get("workstreams") or {}
    gates = {ws: [g for g in [*((meta.get(ws) or {}).get("change_gates") or ()), *read]
                  if isinstance(g, Mapping) and _key(g) in {_key(t) for t in ts.values()}]
             for ws, ts in targets.items()}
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
    """Each view's Workstream -> served key -> its `dependencies.stack_at` reason at ``now_ms`` (one landing read)."""
    found = {view[0]["workstream"]: view[1].get("stack_parent") for view in views if isinstance(view[1], Mapping)}
    changes = {(str(c["change"][0]), c["change"][1]) for cs in found.values() if isinstance(cs, Mapping)
               for c in cs.values()}
    settled = landed(changes)
    return {ws: dependencies.stack_at(cs, now_ms, settled) for ws, cs in found.items()}


def clocked(view: Any, payload: Mapping[str, Any]) -> dict[str, Any]:
    """``payload`` (one view's detail) with its proven stack reasons at the Dashboard's clock now."""
    return dependencies.apply_stack(payload, clock([view], ci_freshness.now_ms()).get(payload["workstream"], {}))


def page_key(stacks: Mapping[str, Any]) -> str:
    """A digest of one list read's served stack reasons (part of its rendered-page memo key)."""
    return json.dumps(stacks, sort_keys=True)
