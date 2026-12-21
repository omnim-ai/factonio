"""Thin shell of a Queued Unit's ``stack_parent`` reason (`dependencies.stack_candidates` decides, `stack_at` clocks).

`gather` runs inside one `/v2` Workstream projection: each Workstream's stamped stack parent targets
(`card_repos.stack_parent_targets`) and their stored gate observations, reusing the ones the Workstream already read
and batch-reading the rest **for display only** (never a refresh, action, attention or closure input); those extra
targets join the view's read set, so a parent gate write re-keys it. `clock` runs per request: one batched landing
read (`trail.merged_prs_from_trail` semantics, by Repository and number on any Workstream), one batched board-wide
read of each parent's known target head (`known_heads`) and the clock, so a warm, scoped or restored view drops the
stack fact once its parent lands or its observation falls due under the existing gate deadline. No forge request.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from typing import Any, Iterable, Optional, Sequence

from .. import trail
from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN, chunked_in_query, load_runs_by_task, read_snapshot
from ..foundation.validators import is_full_sha
from ..metrics.card_repos import change_gate_targets, registered_repo_aliases, registry_snapshot, stack_parent_targets
from ..repos.forge import change_url
from ..verification.panel import parse_json_dict, structured_run_target
from . import ci_freshness, dependencies
from .watermark import open_kanban, open_trail

Targets = dict[str, dict[str, Any]]
_PROBE = "\0stack-parents"  # no Decision Trail row names it: only the parents' own (repo, number) match
_NUMBERS_PER_QUERY = 100  # each wanted number binds three parameters (`_RUNS_NAMING`)
# Runs whose structured PR metadata may name one of the numbers: `pr_number`, or a `published_pr` / `pr_url` ending in it.
_RUNS_NAMING = ("SELECT DISTINCT r.task_id FROM task_runs r JOIN tasks t ON t.id = r.task_id WHERE t.status != 'archived' "
                "AND json_valid(r.metadata) AND ({terms})")
_RUN_TERM = ("CAST(json_extract(r.metadata, '$.pr_number') AS INTEGER) = ? OR json_extract(r.metadata, '$.published_pr') "
             "LIKE ? OR json_extract(r.metadata, '$.pr_url') LIKE ?")


def _key(target: Mapping[str, Any]) -> tuple[str, str, Any]:
    """A Change's canonical identity ``(forge, lowercase owner/repo, number)``."""
    return str(target.get("forge") or ""), str(target.get("repo") or "").strip().lower(), target.get("change_id")


def _handoff(runs: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The PR a Build's own runs hand off (`structured_run_target`, ``{}``: no free-text or header fallback): only
    this makes a card the owner of a parent Change."""
    found = structured_run_target({}, runs)
    return found[0] if found is not None else None


def _owners(conn: sqlite3.Connection, cards: Sequence[Mapping[str, Any]], wanted: Iterable[Mapping[str, Any]]
            ) -> dict[tuple[str, str, Any], set[str]]:
    """Canonical identity -> ids of the Build ``cards`` whose own handoff (`_handoff`) is that ``wanted`` Change on
    its registered forge and host (a handoff URL elsewhere, e.g. before a re-registration, owns nothing): one
    batched run read of only the Builds whose served ``pr`` names one."""
    names = {(n, t["change_id"]): t for t in wanted for n in (str(t["repo"]).lower(), str(t["repo_slug"]).lower())}

    def named(pr: Any) -> Optional[Mapping[str, Any]]:
        return names.get((str(pr.get("repo") or "").strip().lower(), pr.get("number"))) if isinstance(pr, Mapping) else None

    ids = [str(c.get("id")) for c in cards if c.get("phase") == "build" and named(c.get("pr")) is not None]
    out: dict[tuple[str, str, Any], set[str]] = {}
    for cid, runs in (load_runs_by_task(conn, ids) if ids else {}).items():
        pr = _handoff(runs)
        target = named(pr)
        if target is not None and pr is not None and (pr.get("url") is None or dependencies.same_change_host(pr["url"], target)):
            out.setdefault(_key(target), set()).add(str(cid))
    return out


def gather(by_ws: Mapping[Any, Sequence[Mapping[str, Any]]], result: Mapping[str, Any],
           own: Mapping[str, Sequence[Mapping[str, Any]]], registry: Mapping[str, Any],
           builds: Mapping[str, Sequence[Mapping[str, Any]]], conn: sqlite3.Connection
           ) -> tuple[dict[str, Targets], dict[str, list[Mapping[str, Any]]], dict[str, tuple[dict[str, Any], ...]]]:
    """``(stack targets, their gate observations, extra read targets)`` per Workstream of ``by_ws`` (its cards):
    ``builds`` holds each Workstream's `card_memo.build_stamps` (the only stack stamps), ``own`` its
    `change_gate_targets` and ``result`` the `metrics.thread_cards` read (its ``change_gates``). Each Change is
    observed from exactly one source per Workstream (its own read, else one batched read of every Workstream's
    missing parents), so the batch a view is projected in never changes its evidence; each target's ``owners`` are
    the Workstream's Builds handing that Change off (`_owners`)."""
    targets: dict[str, Targets] = {}
    for ws, cards in by_ws.items():
        stamps = {str(b.get("id")): b.get("stack_parent") for b in builds.get(str(ws), ())}
        targets[str(ws)] = {cid: {**t, "url": change_url(registry.get(t["entry"]), t["change_id"])}
                            for cid, t in stack_parent_targets(cards, stamps, registry).items()}
    wanted = {_key(t): t for ts in targets.values() for t in ts.values()}
    owned = _owners(conn, [c for cards in by_ws.values() for c in cards], wanted.values()) if wanted else {}
    mine = {ws: {_key(o) for o in own.get(ws, ())} for ws in targets}
    extra = {ws: tuple({_key(t): {k: t[k] for k in ("forge", "repo", "repo_slug", "change_id")} | {"head_sha": None}
                        for t in ts.values() if _key(t) not in mine[ws]}.values()) for ws, ts in targets.items()}
    batch = {_key(t): t for ts in extra.values() for t in ts}
    read = trail.read_gate_snapshots_for_targets(batch.values()) if batch else []
    meta, gates = result.get("workstreams") or {}, dict[str, list[Mapping[str, Any]]]()
    for ws, ts in targets.items():
        ids = {str(c.get("id")) for c in by_ws.get(ws, ())}
        for t in ts.values():
            t["owners"] = sorted(owned.get(_key(t), set()) & ids)
        need = {_key(t) for t in ts.values()}
        gates[ws] = [*(g for g in (meta.get(ws) or {}).get("change_gates") or ()
                       if isinstance(g, Mapping) and _key(g) in need & mine[ws]),
                     *(g for g in read if isinstance(g, Mapping) and _key(g) in need - mine[ws])]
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


def _cards_naming(conn: sqlite3.Connection, numbers: Sequence[int]) -> dict[str, list[dict[str, Any]]]:
    """Workstream -> its live cards (newest first, as `metrics.thread_cards` orders them) whose structured handoff
    (`structured_run_target`) names a Change numbered one of ``numbers``, each as ``{pr}`` with its newest run's
    full ``head_sha`` (as a served card's `pr` carries it): one batched board-wide read. shortcut: it scans the
    ``task_runs`` metadata JSON once per read holding a stack candidate; upgrade to an indexed (repo, number)
    lookup if boards grow large enough for that to show in read latency."""
    ids: set[str] = set()
    for at in range(0, len(numbers), _NUMBERS_PER_QUERY):
        chunk = numbers[at:at + _NUMBERS_PER_QUERY]
        ids.update(str(r[0]) for r in conn.execute(_RUNS_NAMING.format(terms=" OR ".join([_RUN_TERM] * len(chunk))),
                                                   [p for n in chunk for p in (n, f"%/{n}", f"%/{n}")]))
    tasks = chunked_in_query(conn, f"SELECT id, {KANBAN_WORKSTREAM_COLUMN}, created_at, rowid FROM tasks "
                             "WHERE id IN ({placeholders})", sorted(ids))
    runs = load_runs_by_task(conn, sorted(ids)) if ids else {}
    out: dict[str, list[dict[str, Any]]] = {}
    for tid, ws, _, _ in sorted(tasks, key=lambda t: (t[2] or 0, t[3]), reverse=True):
        own = runs.get(str(tid)) or []
        found = structured_run_target({}, own)
        head = parse_json_dict(own[-1].get("metadata")).get("head_sha") if own else None
        if ws and found is not None and found[0] is not None:
            out.setdefault(str(ws), []).append({"pr": {**found[0], "head_sha": head if is_full_sha(head) else None}})
    return out


def known_heads(changes: Iterable[Sequence[Any]]) -> Optional[dict[dependencies.HeadKey, Optional[str]]]:
    """Each wanted ``(forge, lowercase repo, number)`` -> the target head the board's Workstreams know for it, read
    once per request and never scoped to the projected ones: each Workstream's `change_gate_targets` head over its
    own cards on that Change (`_cards_naming`). One known head: it; none: ``None``; several:
    `dependencies.CONFLICTING_HEAD`. ``None`` (doubt) when `kanban.db` or the registry is unreadable; an absent
    board knows none."""
    wanted = {(str(c[0]), str(c[1]), c[2]) for c in changes}
    if not wanted:
        return {}
    registry = registry_snapshot()[0]
    if registry is None:
        return None
    try:
        with open_kanban() as conn:
            if conn is None:
                return dict.fromkeys(wanted)
            with read_snapshot(conn):
                by_ws = _cards_naming(conn, sorted({n for _, _, n in wanted}))
    except (OSError, sqlite3.Error):
        return None
    known: dict[tuple[str, str, Any], set[str]] = {}
    for cards in by_ws.values():
        for t in change_gate_targets(cards, registry):
            if _key(t) in wanted and t["head_sha"]:
                known.setdefault(_key(t), set()).add(t["head_sha"])
    return {k: None if not known.get(k) else next(iter(known[k])) if len(known[k]) == 1 else dependencies.CONFLICTING_HEAD
            for k in wanted}


def clock(views: Iterable[Any], now_ms: int) -> dict[str, dict[str, dict[str, Any]]]:
    """Each view's Workstream -> served key -> its `dependencies.stack_at` reason at ``now_ms`` (one landing read and
    one `known_heads` read for the whole request, so the views read together never change one another's result)."""
    found = {view[0]["workstream"]: view[1].get("stack_parent") for view in views if isinstance(view[1], Mapping)}
    cands = [c for cs in found.values() if isinstance(cs, Mapping) for c in cs.values()]
    settled = landed({(str(c["change"][0]), c["change"][1]) for c in cands})
    heads = known_heads({tuple(c["target"]) for c in cands if isinstance(c.get("target"), (list, tuple)) and len(c["target"]) == 3})
    return {ws: dependencies.stack_at(cs, now_ms, settled, heads) for ws, cs in found.items()}


def clocked(view: Any, payload: Mapping[str, Any]) -> dict[str, Any]:
    """``payload`` (one view's detail) with its proven stack reasons at the Dashboard's clock now."""
    return dependencies.apply_stack(payload, clock([view], ci_freshness.now_ms()).get(payload["workstream"], {}))


def page_key(stacks: Mapping[str, Any]) -> str:
    """A digest of one list read's served stack reasons (part of its rendered-page memo key)."""
    return json.dumps(stacks, sort_keys=True)
