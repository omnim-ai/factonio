"""The reads behind `metrics.plan_review` (#472): each Workstream's plan review facts (its start entry, canonical
Define Cards and runs, ``plan_decision`` rows, effective ``plan_approval`` and `spec.md` identity), batched over lent
`kanban.db` / `trail.db` connections. The plan gate (`orchestrator.plan_gate`), the owner's write
(`orchestrator.plan_decision`) and the `/v2` read models (`projections.plan_review`) all read through here, so every
surface decides one review from the same facts."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Mapping, Optional, Sequence

from ..config.config.plan import PLUGIN_ID, plan_approval_policy, spec_input
from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN, chunked_in_query, table_columns
from ..trail.store import enrich, query_trail_ro, resolve_db_path, trail_db_exists, workstream_column
from ..verification.panel_parts.stamps import classify_phase
from .plan_review import PLAN_DECISION, DefineFact, PlanFacts, review

Specs = Mapping[str, tuple[Optional[str], str]]  # `config.config.plan.spec_input` per workstream
Presentable = Callable[[Optional[str]], bool]  # whether the shell can serve the whole public plan text


def has_table(conn: Optional[sqlite3.Connection], table: str) -> bool:
    return conn is not None and conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() is not None


@contextmanager
def trail_ro() -> Iterator[Optional[sqlite3.Connection]]:
    """`trail.db` opened read-only (``None`` when absent; ``OSError`` / ``sqlite3.Error`` when unusable)."""
    path = resolve_db_path(None)
    conn = query_trail_ro(path) if trail_db_exists(path) else None
    try:
        yield conn
    finally:
        if conn is not None:
            conn.close()


def is_arena_candidate(title: Any) -> bool:
    """An Arena candidate Card (never a canonical Define: only its completed judge synthesis counts)."""
    text = str(title or "").lower()
    return "[arena:" in text and "[arena:judge]" not in text


def define_facts(rows: Sequence[Sequence[Any]]) -> tuple[DefineFact, ...]:
    """The canonical Define Cards of ``(id, title, status, skills, created_by, newest run id)`` board rows (board order):
    Factonio-created, not archived, never an Arena candidate."""
    out = []
    for card_id, title, status, skills, created_by, run_id in rows:
        if created_by != PLUGIN_ID or status == "archived" or is_arena_candidate(title) \
                or classify_phase({"title": title, "skills": skills}) != "define":
            continue
        out.append(DefineFact(str(card_id), str(status or ""), int(run_id) if type(run_id) is int else None))
    return tuple(out)


def _defines(kconn: sqlite3.Connection, names: Sequence[str]) -> dict[str, tuple[DefineFact, ...]]:
    if not has_table(kconn, "tasks"):
        return {n: () for n in names}
    col = KANBAN_WORKSTREAM_COLUMN
    runs = "(SELECT MAX(r.id) FROM task_runs r WHERE r.task_id = t.id)" if has_table(kconn, "task_runs") else "NULL"
    creator = "t.created_by" if "created_by" in table_columns(kconn, "tasks") else "NULL"
    rows = chunked_in_query(kconn, f"SELECT t.{col}, t.id, t.title, t.status, t.skills, {creator}, {runs} FROM tasks t "
                            f"WHERE t.{col} IN ({{placeholders}}) ORDER BY t.rowid", list(names))
    grouped: dict[str, list[Sequence[Any]]] = {n: [] for n in names}
    for row in rows:
        grouped.setdefault(str(row[0]), []).append(tuple(row[1:]))
    return {n: define_facts(grouped.get(n, [])) for n in names}


def plan_rows(tconn: Optional[sqlite3.Connection], names: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
    """Each workstream's ``start_workstream`` and ``plan_decision`` rows in Decision Trail append order."""
    out: dict[str, list[dict[str, Any]]] = {n: [] for n in names}
    if tconn is None or not has_table(tconn, "decisions"):
        return out
    col = workstream_column(tconn, "decisions")
    rows = enrich(tconn, chunked_in_query(
        tconn, f"SELECT * FROM decisions WHERE {col} IN ({{placeholders}}) AND decision IN ('start_workstream', ?) "
               "ORDER BY rowid", list(names), suffix_params=(PLAN_DECISION,)))
    for row in rows:
        out.setdefault(str(row.get("workstream")), []).append(row)
    return out


def _start(rows: Sequence[Mapping[str, Any]], registry: Mapping[str, Any]) -> tuple[Optional[str], bool]:
    """``(registered repo slug, delivery)`` from the Workstream's first ``start_workstream`` row (``(None, True)``
    without one: no trusted binding)."""
    start = next((r for r in rows if r.get("decision") == "start_workstream"), None)
    if start is None:
        return None, True
    slug = start.get("repo_slug")
    raw = start.get("evidence")
    evidence: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    read_only = evidence.get("read_only") is True or evidence.get("mode") == "investigate"
    return (slug if isinstance(slug, str) and isinstance(registry.get(slug), Mapping) else None), not read_only


def load_plan_facts(kconn: sqlite3.Connection, tconn: Optional[sqlite3.Connection], names: Sequence[str],
                    registry: Mapping[str, Any], settings: Optional[Mapping[str, Any]], specs: Specs,
                    presentable: Presentable) -> dict[str, PlanFacts]:
    """The `PlanFacts` of each workstream in one batch over the lent connections (``settings``: the strict root
    plugin settings, ``None`` when unreadable: an unknown policy, never ``auto``)."""
    if not names:
        return {}
    defines, trail_rows = _defines(kconn, names), plan_rows(tconn, names)
    out = {}
    for name in names:
        repo, delivery = _start(trail_rows[name], registry)
        policy = None if settings is None else plan_approval_policy(registry.get(repo) if repo else None, settings)[0]
        text, token = specs.get(name, (None, "absent"))
        out[name] = PlanFacts(name, repo, delivery, policy, defines[name], token if token != "absent" else None,
                              presentable(text),
                              tuple(r for r in trail_rows[name] if r.get("decision") == PLAN_DECISION))
    return out


def load_one(kconn: sqlite3.Connection, tconn: Optional[sqlite3.Connection], workstream: str,
             registry: Mapping[str, Any], settings: Optional[Mapping[str, Any]], presentable: Presentable
             ) -> tuple[PlanFacts, Optional[dict[str, Any]], Optional[str]]:
    """``(facts, review, spec text)`` of one workstream read now (the spec file is read once, here)."""
    text, token = spec_input(workstream)
    facts = load_plan_facts(kconn, tconn, [workstream], registry, settings, {workstream: (text, token)}, presentable)
    return facts[workstream], review(facts[workstream]), text
